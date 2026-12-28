# Rickenbacker Fire Department Management (v24 - Roster Editor Role)
import streamlit as st
import psycopg2
from psycopg2 import pool as pg_pool
import pandas as pd
import datetime
import calendar
import time
import io
import copy
import itertools
import re
import hashlib
import hmac
import secrets
import warnings
from zoneinfo import ZoneInfo

warnings.filterwarnings('ignore')

# Force calendar to start on Sunday
calendar.setfirstweekday(calendar.SUNDAY)

st.set_page_config(
    page_title="Rickenbacker Fire Department Management",
    layout="wide",
    initial_sidebar_state="expanded"
)

# 🛑 Streamlit Cloud Secrets (No hardcoded plaintext PIN fallback)
DB_URI = st.secrets["DB_URI"]
ADMIN_PIN = str(st.secrets.get("ADMIN_PIN", "") or "").strip()

PBKDF2_PREFIX = "pbkdf2_sha256$"
PBKDF2_ITERATIONS = 200000
MAX_PIN_ATTEMPTS = 5
PIN_LOCKOUT_SECONDS = 300


def is_hashed_pin(stored_val):
    return str(stored_val or "").strip().startswith(PBKDF2_PREFIX)


def hash_pin(plain_pin):
    clean = str(plain_pin or "").strip()
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return f"{PBKDF2_PREFIX}{PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_pin(plain_pin, stored_val):
    clean = str(plain_pin or "").strip()
    stored = str(stored_val or "").strip()
    if not clean or not stored:
        return False
    if is_hashed_pin(stored):
        try:
            _, iter_str, salt, hex_hash = stored.split("$", 3)
            dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt.encode("utf-8"), int(iter_str))
            return hmac.compare_digest(dk.hex(), hex_hash)
        except Exception:
            return False
    return hmac.compare_digest(clean, stored)


def pin_already_in_use(candidate_pin, pin_values_list):
    clean = str(candidate_pin or "").strip()
    if not clean:
        return False
    for existing_val in pin_values_list:
        if verify_pin(clean, existing_val):
            return True
    return False


# Streamlit Fragment decorator with graceful fallback for older Streamlit versions (<1.33)
_ui_fragment = getattr(st, "fragment", getattr(st, "experimental_fragment", lambda fn: fn))


def trigger_full_rerun():
    """Triggers a full-app rerun from inside an @st.fragment so outer roster cards and summary tables refresh immediately."""
    try:
        st.rerun(scope="app")
    except TypeError:
        st.rerun()

# CSS: Top padding adjusted, enlarged radio buttons
st.markdown("""
<style>
.block-container {
    padding-top: 2rem !important;
}
[data-testid="column"] { padding: 0 0.3rem !important; }
[data-testid="stVerticalBlockBorderWrapper"] > div { padding: 0.5rem !important; }

/* Popover list density */
[data-testid="stPopover"] button { padding: 4px 6px !important; min-height: auto !important; height: auto !important; }
[data-testid="stPopover"] button p {
    font-size: 0.82rem !important;
    white-space: normal !important;
    line-height: 1.2 !important;
    margin: 0 !important;
}
hr { margin: 0.8em 0 !important; }

/* Enlarge Sidebar Radio Buttons & Text */
.stRadio div[role="radiogroup"] label {
    padding-top: 6px !important;
    padding-bottom: 6px !important;
}
.stRadio div[role="radiogroup"] p {
    font-size: 1.3rem !important;
    font-weight: 500 !important;
}
.stRadio div[role="radiogroup"] div[data-baseweb="radio"] div {
    transform: scale(1.25);
}
</style>
""", unsafe_allow_html=True)

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ADMIN_DAY_OPTIONS = ["None", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]


def get_station_today():
    """Returns the current date in Rickenbacker Station local time (America/New_York)."""
    try:
        return datetime.datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return (datetime.datetime.utcnow() - datetime.timedelta(hours=4)).date()


def get_station_timestamp_str():
    """Returns the current timestamp in Rickenbacker Station local time (America/New_York)."""
    try:
        return datetime.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return (datetime.datetime.utcnow() - datetime.timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S")


# Checkbox-Based Per-Seat Eligibility Definitions (Checked = Eligible, Unchecked = Ineligible)
# Format: (canonical_seat_key, display_label, ui_group)
SEAT_ELIGIBILITY_ITEMS = [
    ("CH-222 | AC", "CH-222 AC", "Officers & ARO"),
    ("E-221 | Station Captain", "E-221 Station Captain", "Officers & ARO"),
    ("R-221 | Crew Chief", "R-221 Crew Chief", "Officers & ARO"),
    ("ARO | 0700-1200 (Float)", "ARO (Float & Watches)", "Officers & ARO"),
    ("E-221 | Driver/Operator", "E-221 Driver/Operator", "E-221 (Engine)"),
    ("E-221 | Firefighter 1", "E-221 Firefighter 1", "E-221 (Engine)"),
    ("E-221 | Firefighter 2", "E-221 Firefighter 2", "E-221 (Engine)"),
    ("R-221 | Driver/Operator", "R-221 Driver/Operator", "R-221 & Cross-Staff"),
    ("R-221 | Firefighter 1", "R-221 Firefighter 1", "R-221 & Cross-Staff"),
    ("Crash | Driver", "Crash Trucks (Driver)", "R-221 & Cross-Staff"),
    ("Tanker | Driver", "Tanker (Driver)", "R-221 & Cross-Staff"),
]
SEAT_ELIGIBILITY_KEYS = [item[0] for item in SEAT_ELIGIBILITY_ITEMS]
SEAT_ELIGIBILITY_LABEL_MAP = {item[0]: item[1] for item in SEAT_ELIGIBILITY_ITEMS}
SEAT_ELIGIBILITY_GROUPS = ["Officers & ARO", "E-221 (Engine)", "R-221 & Cross-Staff"]

# Backward-compatible mapping for any legacy dropdown strings still stored in the database
LEGACY_RESTRICTION_TO_BLOCKED = {
    "Grounded: Backseat Only (E-221 / R-221 FF Seats — Still Drives Crash)": {
        "CH-222 | AC", "E-221 | Station Captain", "R-221 | Crew Chief",
        "E-221 | Driver/Operator", "R-221 | Driver/Operator", "ARO | 0700-1200 (Float)"
    },
    "Grounded: Backseat & ARO Only (No Officer / No Structural Driver)": {
        "CH-222 | AC", "E-221 | Station Captain", "R-221 | Crew Chief",
        "E-221 | Driver/Operator", "R-221 | Driver/Operator"
    },
    "No Officer Seats (Driver, Backseat & ARO Allowed)": {
        "CH-222 | AC", "E-221 | Station Captain", "R-221 | Crew Chief"
    },
    "No Engine Driver (R-221 Driver, Backseat & ARO Allowed)": {
        "E-221 | Driver/Operator"
    },
    "No Rescue Driver (E-221 Driver, Backseat & ARO Allowed)": {
        "R-221 | Driver/Operator"
    },
}


def parse_blocked_seats(raw_val):
    """
    Parses a Personnel.Seat_Restriction string into a set of canonical ineligible seat keys.
    Empty or 'None' means eligible for all seats. Supports both new 'BLOCKED:...' format
    and legacy dropdown strings seamlessly.
    """
    val = str(raw_val or "").strip()
    if not val or val.lower() in ("none", "nan", "all"):
        return set()
    if val in LEGACY_RESTRICTION_TO_BLOCKED:
        return set(LEGACY_RESTRICTION_TO_BLOCKED[val])
    if val.startswith("BLOCKED:"):
        raw_items = val[len("BLOCKED:"):].split(",")
        return {s.strip() for s in raw_items if s.strip() in SEAT_ELIGIBILITY_LABEL_MAP}
    return set()


def encode_blocked_seats(blocked_set):
    """Encodes a set of ineligible seat keys into the canonical DB string ('None' if all eligible)."""
    ordered = [k for k in SEAT_ELIGIBILITY_KEYS if k in blocked_set]
    if not ordered:
        return "None"
    return "BLOCKED:" + ",".join(ordered)


def format_restriction_summary(raw_val):
    """Returns a clean human-readable summary of ineligible seats for tables, cards, and audit logs."""
    blocked = parse_blocked_seats(raw_val)
    if not blocked:
        return "All Eligible"
    labels = [SEAT_ELIGIBILITY_LABEL_MAP[k] for k in SEAT_ELIGIBILITY_KEYS if k in blocked]
    return "Ineligible: " + ", ".join(labels)


def render_seat_eligibility_checkboxes(key_prefix, initial_blocked_set):
    """
    Renders grouped seat eligibility checkboxes (Checked = Eligible, Unchecked = Ineligible)
    across 3 columns and returns the resulting set of blocked (unchecked) seat keys.
    """
    st.markdown("**Seat Assignment Eligibility** *(Checked = Eligible, Unchecked = Ineligible)*")
    cols = st.columns(3)
    blocked_out = set()
    for col_idx, grp_name in enumerate(SEAT_ELIGIBILITY_GROUPS):
        with cols[col_idx]:
            st.caption(f"**{grp_name}**")
            for seat_key, seat_lbl, item_grp in SEAT_ELIGIBILITY_ITEMS:
                if item_grp != grp_name:
                    continue
                is_elig = st.checkbox(
                    seat_lbl,
                    value=(seat_key not in initial_blocked_set),
                    key=f"{key_prefix}_{seat_key}"
                )
                if not is_elig:
                    blocked_out.add(seat_key)
    return blocked_out


def get_icon(entry_type):
    icons = {
        "Annual Leave": "🏖️", "Sick Leave": "🤒", "Paternity Leave": "🍼", "Union Leave": "🤝",
        "Bereavement Leave": "🕊️", "Medical Leave": "🏥", "Military Leave": "🪖",
        "Jury Duty": "⚖️", "NFPA Physical": "🩺", "Personal Leave": "👤",
        "Disability Leave": "♿", "Training": "📚", "Voluntary": "💰",
        "Mandatory": "🚨", "Guard Personnel On-Duty": "🫡"
    }
    return icons.get(entry_type, "📌")



RSD_EVENT_TYPES = {
    "121st RSD",
    "178th RSD",
    "179th RSD",
    "180th RSD",
    "445th RSD",
}

EVENT_TYPE_OPTIONS = [
    "Training",
    "OI Review",
    "Building Familiarization",
    "Meeting",
    "Inspection",
    "Important Event",
    "121st RSD",
    "178th RSD",
    "179th RSD",
    "180th RSD",
    "445th RSD",
    "Other"
]


def is_rsd_event_type(event_type):
    et = str(event_type or "").strip()
    return et in RSD_EVENT_TYPES or et.upper().endswith(" RSD")


def get_event_icon(event_type):
    et = str(event_type or "").strip()
    if is_rsd_event_type(et):
        return "🪖"
    return {
        "Training": "📚",
        "OI Review": "📘",
        "Building Familiarization": "🏢",
        "Meeting": "🗣️",
        "Inspection": "🔍",
        "Important Event": "⭐",
        "Other": "📅"
    }.get(et, "📅")


def expand_event_date_range(date_range_val):
    """Expands a Streamlit date_input single date or (start, end) tuple into an ordered list of YYYY-MM-DD strings."""
    if isinstance(date_range_val, (tuple, list)):
        if not date_range_val:
            return []
        s_dt = date_range_val[0]
        e_dt = date_range_val[1] if len(date_range_val) > 1 and date_range_val[1] is not None else s_dt
    else:
        s_dt = e_dt = date_range_val
    if e_dt < s_dt:
        s_dt, e_dt = e_dt, s_dt
    return [(s_dt + datetime.timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range((e_dt - s_dt).days + 1)]


def format_event_time_span(start_t, end_t):
    s = str(start_t or "").strip()
    e = str(end_t or "").strip()
    if s.lower() in ("nan", "none"):
        s = ""
    if e.lower() in ("nan", "none"):
        e = ""
    if s and e:
        return f"{s}-{e}"
    if s:
        return s
    if e:
        return e
    return ""


def parse_monthly_training_pairs(mt_str, inst_str):
    """
    Splits semicolon-separated Monthly Training topics and pairs each topic with its instructor.
    Handles formats like:
      "Fire Suppression Systems [T2, T3]; Installation Emergency Management [T3]"
      "FF Schaefer (Fire Suppression Systems); Capt. Lambert (Installation Emergency Management)"
    """
    mt_clean = str(mt_str or "").strip()
    inst_clean = str(inst_str or "").strip()
    if not mt_clean or mt_clean.lower() in ("none scheduled", "-", "n/a", "nan", "weekend - no scheduled training"):
        return []

    topics = [t.strip() for t in mt_clean.split(";") if t.strip()]
    inst_parts = [p.strip() for p in inst_clean.split(";") if p.strip() and p.strip() != "-"]

    results = []
    if len(topics) == 1:
        single_inst = inst_parts[0] if inst_parts else "-- None --"
        t_base = re.sub(r"\s*\[[^\]]+\]\s*$", "", topics[0]).strip()
        if t_base and single_inst.endswith(f"({t_base})"):
            single_inst = single_inst[:-len(f"({t_base})")].strip()
        results.append((topics[0], single_inst))
        return results

    for idx, topic in enumerate(topics):
        t_base = re.sub(r"\s*\[[^\]]+\]\s*$", "", topic).strip()
        matched_inst = None

        for ip in inst_parts:
            if t_base and ip.lower().endswith(f"({t_base.lower()})"):
                matched_inst = ip[:-len(f"({t_base})")].strip()
                break

        if not matched_inst and idx < len(inst_parts):
            ip = inst_parts[idx]
            m_tail = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", ip)
            if m_tail and m_tail.group(2).strip().lower() != "chief of training":
                matched_inst = m_tail.group(1).strip()
            else:
                matched_inst = ip

        if not matched_inst:
            matched_inst = inst_parts[0] if inst_parts else "-- None --"

        results.append((topic, matched_inst))
    return results


def parse_training_schedule_dataframe(df_in, default_start="", default_end="", include_buffer_days=False):
    """
    Parses a Rickenbacker Training Schedule Excel sheet (Tab 1 layout) into a list of
    (target_date, event_type, description, start_time, end_time, instructor) tuples.
    Automatically detects header rows even if the Excel sheet has a title banner above the headers.
    """
    if df_in is None or df_in.empty:
        return []

    df_work = df_in.copy()
    col_strs = [str(c).strip().lower() for c in df_work.columns]
    if not any("date" in cs for cs in col_strs):
        # Look for header row within the first 10 rows
        hdr_idx = None
        for r_idx in range(min(10, len(df_work))):
            row_vals = [str(v).strip().lower() for v in df_work.iloc[r_idx].tolist()]
            if any(v == "date" or "scheduled date" in v for v in row_vals):
                hdr_idx = r_idx
                break
        if hdr_idx is not None:
            df_work.columns = [str(v).strip() for v in df_work.iloc[hdr_idx].tolist()]
            df_work = df_work.iloc[hdr_idx + 1:].reset_index(drop=True)

    def find_col(patterns):
        for col in df_work.columns:
            cl = str(col).strip().lower()
            if all(p in cl for p in patterns):
                return col
        return None

    date_col = find_col(["date"])
    mt_col = find_col(["monthly training"]) or find_col(["scheduled", "training"])
    mt_inst_col = find_col(["monthly training", "instructor"])
    cat_col = find_col(["category"])
    oi_bldg_col = find_col(["assigned oi"]) or find_col(["building"])
    oi_inst_col = find_col(["oi / building", "instructor"]) or find_col(["building", "instructor"])

    if not date_col:
        return []

    parsed_events = []
    for _, row in df_work.iterrows():
        raw_dt = row.get(date_col)
        if pd.isna(raw_dt):
            continue
        dt_str = ""
        if isinstance(raw_dt, (datetime.datetime, datetime.date, pd.Timestamp)):
            dt_str = raw_dt.strftime("%Y-%m-%d")
        else:
            s_val = str(raw_dt).strip()
            m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})", s_val)
            if m_iso:
                dt_str = m_iso.group(1)
            else:
                try:
                    dt_parsed = pd.to_datetime(s_val)
                    dt_str = dt_parsed.strftime("%Y-%m-%d")
                except Exception:
                    continue
        if not dt_str:
            continue

        # 1. Monthly Training topics
        if mt_col:
            mt_val = "" if pd.isna(row.get(mt_col)) else str(row.get(mt_col)).strip()
            mt_inst_val = "" if (not mt_inst_col or pd.isna(row.get(mt_inst_col))) else str(row.get(mt_inst_col)).strip()
            for desc, inst in parse_monthly_training_pairs(mt_val, mt_inst_val):
                parsed_events.append((dt_str, "Training", desc, default_start, default_end, inst))

        # 2. OI / Base Building assignments
        if oi_bldg_col:
            cat_val = "" if (not cat_col or pd.isna(row.get(cat_col))) else str(row.get(cat_col)).strip()
            item_val = "" if pd.isna(row.get(oi_bldg_col)) else str(row.get(oi_bldg_col)).strip()
            inst_val = "" if (not oi_inst_col or pd.isna(row.get(oi_inst_col))) else str(row.get(oi_inst_col)).strip()
            if inst_val in ("", "-", "nan", "None"):
                inst_val = "-- None --"
            if not item_val or item_val in ("-", "nan", "None"):
                continue

            cat_low = cat_val.lower()
            if "buffer" in cat_low or "make-up" in cat_low or "holiday buffer" in item_val.lower():
                if include_buffer_days:
                    parsed_events.append((dt_str, "Training", item_val, default_start, default_end, inst_val))
            elif "operating instruction" in cat_low or item_val.upper().startswith("OI "):
                parsed_events.append((dt_str, "OI Review", item_val, default_start, default_end, inst_val))
            elif "building" in cat_low or item_val.lower().startswith("bldg"):
                parsed_events.append((dt_str, "Building Familiarization", item_val, default_start, default_end, inst_val))
            else:
                parsed_events.append((dt_str, "Training", item_val, default_start, default_end, inst_val))

    return parsed_events


B_SHIFT_2027_TRAINING_EVENTS = [
    ('2027-01-06', 'OI Review', 'OI 32-01: Work Schedules', 'Capt. Lambert'),
    ('2027-01-12', 'Building Familiarization', 'Bldg. 820', 'Capt. Lambert'),
    ('2027-01-15', 'OI Review', 'OI 32-02: Station Wear and Uniforms', 'LT Roach'),
    ('2027-01-18', 'Building Familiarization', 'Bldg. 846 (Upper Compound & Army Reserve)', 'LT Roach'),
    ('2027-01-21', 'OI Review', 'OI 32-03: Notification of Support Agencies', 'FF Downing'),
    ('2027-01-27', 'Building Familiarization', 'Bldg. 848', 'FF Downing'),
    ('2027-02-02', 'Training', 'Mechanical Advantage (Ropes) [T1, T3]', 'Capt. Lambert'),
    ('2027-02-02', 'OI Review', 'OI 32-05: FD Training Program', 'FF Rickord'),
    ('2027-02-05', 'Training', 'Standard Operating Procedures [T2, T3]', 'LT Roach'),
    ('2027-02-05', 'Training', 'Near Miss Report [T1, T2, T3]', 'FF Downing'),
    ('2027-02-05', 'Building Familiarization', 'Bldg. 849', 'FF Rickord'),
    ('2027-02-08', 'Training', 'Salvage and Overhaul [T1]', 'FF Rickord'),
    ('2027-02-08', 'Training', 'Water Supplies, Fire Hose & Fire Streams [T1, T2]', 'FF Elswick'),
    ('2027-02-08', 'Training', 'Pump Operations & Fireground Hydraulics [T1, T2]', 'FF Mefford'),
    ('2027-02-08', 'OI Review', 'OI 32-06: Staffing and OT', 'FF Elswick'),
    ('2027-02-11', 'Training', 'ARFF Vehicle Proficiency Training [T1]', 'FF Payne'),
    ('2027-02-11', 'Building Familiarization', 'Bldg. 864', 'FF Elswick'),
    ('2027-02-17', 'Training', 'Fire Suppression Systems [T2, T3]', 'FF Schaefer'),
    ('2027-02-17', 'Training', 'Installation Emergency Management [T3]', 'Capt. Lambert'),
    ('2027-02-17', 'OI Review', 'OI 32-07: RIT Procedures', 'FF Mefford'),
    ('2027-02-23', 'Building Familiarization', 'Bldg. 872', 'FF Mefford'),
    ('2027-02-26', 'OI Review', 'OI 32-08: Attach 5, Respiratory Protection Program', 'FF Payne'),
    ('2027-03-01', 'Training', 'Fire Alarm Systems [T1, T2, T3]', 'FF Martin'),
    ('2027-03-01', 'Training', 'Fire Hazard ID & Mitigation [T1, T2, T3]', 'Capt. Lambert'),
    ('2027-03-01', 'Building Familiarization', 'Bldg. 875', 'FF Payne'),
    ('2027-03-04', 'Training', 'Health & Wellness [T1, T2, T3]', 'LT Roach'),
    ('2027-03-04', 'Training', 'SAPR for First Responders [T1, T2, T3]', 'FF Downing'),
    ('2027-03-04', 'OI Review', 'OI 32-09: FD Driver Operations', 'FF Schaefer'),
    ('2027-03-10', 'Training', 'Ropes and Knots [T1, T2]', 'FF Rickord'),
    ('2027-03-10', 'Building Familiarization', 'Bldg. 876', 'FF Schaefer'),
    ('2027-03-16', 'Training', 'PPE Daily Inspection [T1, T2]', 'FF Elswick'),
    ('2027-03-16', 'Training', 'PPE Risk Enterprise Assessment [T3]', 'Capt. Lambert'),
    ('2027-03-16', 'OI Review', 'OI 32-10: Departmental Radios', 'FF Martin'),
    ('2027-03-19', 'Training', 'Shoring [T1, T3]', 'FF Mefford'),
    ('2027-03-19', 'Building Familiarization', 'Bldg. 879', 'FF Martin'),
    ('2027-03-22', 'OI Review', 'OI 32-11: Emergency Incident Rehab', 'Capt. Lambert'),
    ('2027-03-25', 'Building Familiarization', 'Bldg. 883', 'Capt. Lambert'),
    ('2027-03-31', 'OI Review', 'OI 32-12: RFD Organization and Structure', 'LT Roach'),
    ('2027-04-06', 'Training', 'Fire Behavior [T1]', 'FF Payne'),
    ('2027-04-06', 'Training', 'Wildland Urban Interface [T1, T2, T3]', 'FF Schaefer'),
    ('2027-04-06', 'Building Familiarization', 'Bldg. 885', 'LT Roach'),
    ('2027-04-09', 'Training', 'Ladders [T1]', 'FF Martin'),
    ('2027-04-09', 'Training', 'Patient Packaging [T1, T3]', 'Capt. Lambert'),
    ('2027-04-09', 'OI Review', 'OI 32-13: Personnel Accountability System', 'FF Downing'),
    ('2027-04-12', 'Training', 'Structural Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-04-12', 'Training', 'Engine / MWS Vehicle Proficiency [T1]', 'LT Roach'),
    ('2027-04-12', 'Building Familiarization', 'Bldg. 887', 'FF Downing'),
    ('2027-04-15', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Downing'),
    ('2027-04-15', 'Training', 'Life Safety & Code Enforcement [T2, T3]', 'FF Rickord'),
    ('2027-04-15', 'OI Review', 'OI 32-14: Member Assistance Program', 'FF Rickord'),
    ('2027-04-21', 'Training', 'C-26 Egress / Familiarization [T1, T2, T3]', 'FF Elswick'),
    ('2027-04-21', 'Building Familiarization', 'Bldg. 888', 'FF Rickord'),
    ('2027-04-27', 'OI Review', 'OI 32-15: Infectious Control', 'FF Elswick'),
    ('2027-04-30', 'Building Familiarization', 'Marine Corps and Naval Reserve', 'FF Elswick'),
    ('2027-05-03', 'Training', 'Aircraft Response & Firefighting Principles [T1, T2]', 'FF Mefford'),
    ('2027-05-03', 'Training', 'ARFF Vehicle Proficiency Training [T1]', 'FF Payne'),
    ('2027-05-03', 'OI Review', 'OI 32-16: PPE and Clothing', 'FF Mefford'),
    ('2027-05-06', 'Training', 'Vehicle Safety / Emergency Vehicle Ops [T1, T2]', 'FF Schaefer'),
    ('2027-05-06', 'Training', 'Near Miss Report [T1, T2, T3]', 'FF Martin'),
    ('2027-05-06', 'Training', 'Planning for Resource Allocation [T3]', 'Capt. Lambert'),
    ('2027-05-06', 'Training', 'Field Inspections [T2, T3]', 'Capt. Lambert'),
    ('2027-05-06', 'Building Familiarization', 'Bldg. 903', 'FF Mefford'),
    ('2027-05-12', 'Training', 'Fire Control [T1, T2]', 'LT Roach'),
    ('2027-05-12', 'Training', 'Ventilation [T1, T2]', 'FF Downing'),
    ('2027-05-12', 'Training', 'Salvage and Overhaul [T1, T2]', 'FF Rickord'),
    ('2027-05-12', 'OI Review', 'OI 32-17: Incident Command System', 'FF Payne'),
    ('2027-05-18', 'Training', 'LIVE BURNS', 'AC McNamara (Chief of Training)'),
    ('2027-05-18', 'Building Familiarization', 'Bldg. 904', 'FF Payne'),
    ('2027-05-21', 'Training', 'UH-60 Egress / Familiarization [T1, T2, T3]', 'FF Elswick'),
    ('2027-05-21', 'OI Review', 'OI 32-18: Civil Disturbance Response', 'FF Schaefer'),
    ('2027-05-24', 'Building Familiarization', 'Bldg. 909', 'FF Schaefer'),
    ('2027-05-27', 'OI Review', 'OI 32-19: Critical Incident Stress Program', 'FF Martin'),
    ('2027-06-02', 'Training', 'Fireground Search & Rescue [T1, T2]', 'FF Mefford'),
    ('2027-06-02', 'Training', 'Fireground Survival / RIT [T1, T2, T3]', 'FF Payne'),
    ('2027-06-02', 'Training', 'SCBA [T1]', 'FF Schaefer'),
    ('2027-06-02', 'Building Familiarization', 'Bldg. 911', 'FF Martin'),
    ('2027-06-08', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Martin'),
    ('2027-06-08', 'Training', 'NIOSH Annual FF Fatality Study [T1, T2, T3]', 'Capt. Lambert'),
    ('2027-06-08', 'OI Review', 'OI 32-20: HazMat Chemical Incidents', 'Capt. Lambert'),
    ('2027-06-11', 'Training', 'Forcible Entry [T1, T2]', 'LT Roach'),
    ('2027-06-11', 'Training', 'Vehicle Extrication [T1, T2]', 'FF Downing'),
    ('2027-06-11', 'Building Familiarization', 'Bldg. 915', 'Capt. Lambert'),
    ('2027-06-14', 'OI Review', 'OI 32-21: Post Incident Critique', 'LT Roach'),
    ('2027-06-17', 'Building Familiarization', 'Bldg. 916 (Access Rd & Baker Dr)', 'LT Roach'),
    ('2027-06-23', 'OI Review', 'OI 32-22: On-Scene Rapid Resupply of Crash Vehicles', 'FF Downing'),
    ('2027-06-29', 'Building Familiarization', 'Bldg. 917', 'FF Downing'),
    ('2027-07-02', 'Training', 'HazMat (to include POL Firefighting) [T1, T2, T3]', 'FF Rickord'),
    ('2027-07-02', 'OI Review', 'OI 32-23: Confined Space', 'FF Rickord'),
    ('2027-07-05', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Elswick'),
    ('2027-07-05', 'Training', 'Near Miss Report [T1, T2, T3]', 'FF Mefford'),
    ('2027-07-05', 'Training', 'PPE Daily Inspection [T1, T2]', 'FF Payne'),
    ('2027-07-05', 'Building Familiarization', 'Bldg. 918', 'FF Rickord'),
    ('2027-07-08', 'OI Review', 'OI 32-24: Fire Alarm and Reporting Procedures', 'FF Elswick'),
    ('2027-07-14', 'Building Familiarization', 'Bldg. 919', 'FF Elswick'),
    ('2027-07-20', 'OI Review', 'OI 32-25: Recall of Off Duty FD Personnel', 'FF Mefford'),
    ('2027-07-23', 'Building Familiarization', 'Bldg. 920', 'FF Mefford'),
    ('2027-07-26', 'OI Review', 'OI 32-26: D/O Inspection and Maintenance of FD Vehicles', 'FF Payne'),
    ('2027-07-29', 'Building Familiarization', 'Bldg. 921', 'FF Payne'),
    ('2027-08-04', 'Training', 'Incident Command System [T1, T2, T3]', 'FF Schaefer'),
    ('2027-08-04', 'OI Review', 'OI 32-28: FACC Operations', 'FF Schaefer'),
    ('2027-08-10', 'Training', 'Ladders [T1, T2]', 'FF Martin'),
    ('2027-08-10', 'Training', 'Ropes and Knots [T1]', 'Capt. Lambert'),
    ('2027-08-10', 'Building Familiarization', 'Bldg. 922', 'FF Schaefer'),
    ('2027-08-13', 'Training', 'Fireground Survival / RIT [T1, T2, T3]', 'LT Roach'),
    ('2027-08-13', 'Training', 'Structural Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-08-13', 'OI Review', 'OI 32-29: Support Vehicles and Equipment', 'FF Martin'),
    ('2027-08-16', 'Training', 'KC-135 Egress / Familiarization [T1, T2, T3]', 'FF Downing'),
    ('2027-08-16', 'Training', 'ARFF Vehicle Proficiency Training [T1]', 'FF Rickord'),
    ('2027-08-16', 'Building Familiarization', 'Bldg. 929', 'FF Martin'),
    ('2027-08-19', 'OI Review', 'OI 32-30: Mutual Aid', 'Capt. Lambert'),
    ('2027-08-25', 'Building Familiarization', 'Bldg. 930', 'Capt. Lambert'),
    ('2027-08-31', 'OI Review', 'OI 32-31: Emergency Response On/Off Base', 'LT Roach'),
    ('2027-09-03', 'Training', 'Fire Control [T1]', 'FF Elswick'),
    ('2027-09-03', 'Training', 'Ventilation [T1]', 'FF Mefford'),
    ('2027-09-03', 'Building Familiarization', 'Bldg. 932', 'LT Roach'),
    ('2027-09-06', 'Training', 'Confined Space Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-09-06', 'OI Review', 'OI 32-32: D/O Training Procedures', 'FF Downing'),
    ('2027-09-09', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Payne'),
    ('2027-09-09', 'Training', 'Incident Safety Officer (ISO) Responsibilities [T2, T3]', 'FF Schaefer'),
    ('2027-09-09', 'Building Familiarization', 'Bldg. 933', 'FF Downing'),
    ('2027-09-15', 'Training', 'Pump Operations & Fireground Hydraulics [T1, T2]', 'FF Martin'),
    ('2027-09-15', 'Training', 'Water Supplies, Fire Hose & Fire Streams [T1]', 'Capt. Lambert'),
    ('2027-09-15', 'OI Review', 'OI 32-33: Occupational Health and Safety', 'FF Rickord'),
    ('2027-09-21', 'Training', 'C-26 Egress / Familiarization [T1, T2, T3]', 'LT Roach'),
    ('2027-09-21', 'Building Familiarization', 'Bldg. 939', 'FF Rickord'),
    ('2027-09-24', 'OI Review', 'OI 32-34: Aircraft Hot Brakes and Wheel Fires', 'FF Elswick'),
    ('2027-09-27', 'Building Familiarization', 'Bldg. 940', 'FF Elswick'),
    ('2027-09-30', 'OI Review', 'OI 32-35: Fuel Spill Procedures', 'FF Mefford'),
    ('2027-10-06', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Downing'),
    ('2027-10-06', 'Building Familiarization', 'Bldg. 941', 'FF Mefford'),
    ('2027-10-12', 'Training', 'Installation Explosive Safety [T1, T2, T3]', 'FF Rickord'),
    ('2027-10-12', 'Training', 'Vehicle Safety / Emergency Vehicle Ops [T1, T2]', 'FF Elswick'),
    ('2027-10-12', 'OI Review', 'OI 32-36: Selective Response', 'FF Payne'),
    ('2027-10-15', 'Training', 'Vehicle Extrication [T1]', 'FF Mefford'),
    ('2027-10-15', 'Building Familiarization', 'Bldg. 943', 'FF Payne'),
    ('2027-10-18', 'Training', 'HazMat Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-10-18', 'OI Review', 'OI 32-37: Emergency Medical Response', 'FF Schaefer'),
    ('2027-10-21', 'Training', 'UH-60 Egress / Familiarization [T1, T2, T3]', 'FF Payne'),
    ('2027-10-21', 'Building Familiarization', 'Bldg. 944', 'FF Schaefer'),
    ('2027-10-27', 'OI Review', 'OI 32-38: Risk Management Plan', 'FF Martin'),
    ('2027-11-02', 'Training', 'Forcible Entry [T1]', 'FF Schaefer'),
    ('2027-11-02', 'Training', 'Fireground Search & Rescue [T1]', 'FF Martin'),
    ('2027-11-02', 'Building Familiarization', 'Bldg. 945', 'FF Martin'),
    ('2027-11-05', 'Training', 'Structural Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-11-05', 'Training', 'Structural / MWS Vehicle Proficiency [T1]', 'Capt. Lambert'),
    ('2027-11-05', 'OI Review', 'OI 32-39: Ballistic Vest Wear and Use', 'FF Downing'),
    ('2027-11-08', 'Training', 'Near Miss Report [T1, T2, T3]', 'LT Roach'),
    ('2027-11-08', 'Training', 'Strategic / Master Planning [T3]', 'Capt. Lambert'),
    ('2027-11-08', 'Building Familiarization', 'Bldg. 946', 'Capt. Lambert'),
    ('2027-11-11', 'Training', 'ARFF Vehicle Proficiency Training [T1]', 'FF Downing'),
    ('2027-11-11', 'OI Review', 'OI 32-40: Bed Bug Procedures', 'FF Rickord'),
    ('2027-11-17', 'Training', 'Type 3 Incident Exercise [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-11-17', 'Building Familiarization', 'Bldg. 950', 'LT Roach'),
    ('2027-11-23', 'OI Review', 'OI 32-41: Urgent Mayday Communications', 'FF Elswick'),
    ('2027-11-26', 'Building Familiarization', 'Bldg. 1880', 'FF Rickord'),
    ('2027-11-29', 'OI Review', 'OI 32-42: Hydrant Testing Procedures', 'FF Payne'),
    ('2027-12-02', 'Training', 'Fall Protection [T1, T2, T3]', 'FF Rickord'),
    ('2027-12-02', 'Training', 'Health & Safety Program [T2, T3]', 'FF Elswick'),
    ('2027-12-02', 'Training', 'Health / Wellness [T1, T2, T3]', 'FF Mefford'),
    ('2027-12-02', 'Building Familiarization', 'Bldg. 2000', 'FF Mefford'),
    ('2027-12-08', 'Training', 'Infectious Disease [T1, T2, T3]', 'FF Payne'),
    ('2027-12-08', 'Training', 'Type 3 Incident Tabletop [T1, T2, T3]', 'AC McNamara (Chief of Training)'),
    ('2027-12-08', 'OI Review', 'OI 32-43: Hose Testing Procedures', 'FF Schaefer'),
    ('2027-12-14', 'Building Familiarization', 'Bldg. 2004', 'FF Payne'),
    ('2027-12-17', 'OI Review', 'OI 32-44: ARFF Time & Distance', 'FF Martin'),
    ('2027-12-20', 'Building Familiarization', 'Bldg. 2005', 'FF Schaefer'),
]




# --- BULK LEAVE CALENDAR PARSER & OFFICIAL 2027 PRELOAD ---
MCNAMARA_THU_EFFECTIVE_DATE = "2027-01-14"

LEAVE_CALENDAR_NON_LEAVE_KEYWORDS = [
    "air show", "live fire", "burn day", "last day",
    "daylight savings", "time change", "vertex42", "calendars",
    "pp end", "holiday", "notes"
]

LEAVE_NAME_ALIASES = {
    "moller": "moeller",
    "oneil": "payne",
    "oneal": "payne",
    "bissett": "bisset ii",
    "bisset": "bisset ii",
    "bissett ii": "bisset ii",
}


def _norm_leave_hhmm(tok):
    d = re.sub(r"\D", "", str(tok or ""))
    if not d:
        return "0700"
    if len(d) <= 2:
        return f"{int(d):02d}00"
    if len(d) == 3:
        return "0" + d
    return d[:4]


def resolve_leave_personnel_name(raw_name, personnel_df_local, day_shift=None):
    """
    Maps a calendar shorthand name (e.g., 'Roach, M', 'P. Roach', 'Moller', 'Bissett', 'Mcnamara')
    to the exact `Personnel.Name` stored in Supabase. Returns `(matched_name, is_exact_match)`.
    """
    clean = re.sub(r"\s+", " ", str(raw_name or "")).strip()
    if not clean:
        return "", False

    low = clean.lower()
    low_np = re.sub(r"[.,']", "", low).strip()
    low_np = LEAVE_NAME_ALIASES.get(low_np, low_np)

    if personnel_df_local is None or personnel_df_local.empty:
        return clean, False

    rows_info = [
        (str(r['name']).strip(), str(r.get('shift', '') or '').strip().upper())
        for _, r in personnel_df_local.iterrows()
    ]

    # 1. Exact case-insensitive match
    for dbn, _ in rows_info:
        if dbn.lower() == low:
            return dbn, True

    # 2. Punctuation-stripped match (including alias normalization)
    for dbn, _ in rows_info:
        d_np = re.sub(r"[.,']", "", dbn.lower()).strip()
        if d_np == low_np or LEAVE_NAME_ALIASES.get(d_np, d_np) == low_np:
            return dbn, True

    # 3. Special disambiguation for Matthew Roach (B-Shift) vs Paul Roach (A-Shift)
    if "roach" in low_np:
        toks = low_np.split()
        want_m = any(t in ("m", "matt", "matthew") for t in toks) or (not any(t in ("p", "paul") for t in toks) and str(day_shift or "").upper() == "B")
        want_p = any(t in ("p", "paul") for t in toks) or (not any(t in ("m", "matt", "matthew") for t in toks) and str(day_shift or "").upper() == "A")
        for dbn, dbsh in rows_info:
            d_np = re.sub(r"[.,']", "", dbn.lower()).strip()
            if "roach" not in d_np:
                continue
            d_toks = d_np.split()
            if want_m and (any(t in ("m", "matt", "matthew") for t in d_toks) or dbsh == "B"):
                return dbn, True
            if want_p and (any(t in ("p", "paul") for t in d_toks) or dbsh == "A"):
                return dbn, True

    # 4. Last-name token match (ignoring generational suffixes like II / III / Jr / Sr)
    suffix_tokens = {"jr", "sr", "ii", "iii", "iv"}
    low_base_toks = [t for t in low_np.split() if t not in suffix_tokens]
    low_base = low_base_toks[-1] if low_base_toks else low_np

    for dbn, _ in rows_info:
        d_np = re.sub(r"[.,']", "", dbn.lower()).strip()
        d_base_toks = [t for t in d_np.split() if t not in suffix_tokens]
        d_base = d_base_toks[-1] if d_base_toks else d_np
        if d_np == low_np or (low_np and d_np.split()[-1] == low_np) or (low_base and d_base == low_base):
            return dbn, True

    return clean, False


def parse_leave_calendar_workbook(uploaded_file, personnel_df_local):
    """
    Parses either:
      (a) A Vertex42-style 12-month RFD Leave Calendar workbook (tabs Jan..Dec), OR
      (b) A flat Excel table with Target_Date / Name columns.
    Returns `(parsed_rows_list, skipped_notes_list)` where each parsed row is a dict ready for review/import.
    """
    import openpyxl

    uploaded_file.seek(0)
    wb = openpyxl.load_workbook(uploaded_file, data_only=True)
    sheet_names = wb.sheetnames

    anchor_dt_local = datetime.date(2026, 9, 16)
    month_abbrevs = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"}

    # Check if this is a monthly calendar workbook
    is_monthly_cal = any(s.strip().lower()[:3] in month_abbrevs for s in sheet_names)
    parsed_rows = []
    skipped_notes = []
    seen_keys = set()

    if is_monthly_cal:
        # Detect primary calendar year from first valid date cell across sheets
        primary_year = None
        for sn in sheet_names:
            ws_y = wb[sn]
            for r in range(1, min(15, ws_y.max_row + 1)):
                for c in range(1, min(15, ws_y.max_column + 1)):
                    v = ws_y.cell(r, c).value
                    if isinstance(v, (datetime.datetime, datetime.date)) and v.year >= 2020:
                        primary_year = v.year
                        break
                if primary_year:
                    break
            if primary_year:
                break
        if not primary_year:
            primary_year = get_station_today().year

        for sname in sheet_names:
            ws = wb[sname]
            is_dec_sheet = sname.strip().lower().startswith("dec")
            # Locate date header rows dynamically
            date_rows = []
            for r in range(4, ws.max_row + 1):
                for c in range(1, min(15, ws.max_column + 1), 2):
                    v = ws.cell(r, c).value
                    if isinstance(v, (datetime.datetime, datetime.date)):
                        if r not in date_rows:
                            date_rows.append(r)
            date_rows.sort()

            for idx_dr, dr in enumerate(date_rows):
                next_dr = date_rows[idx_dr + 1] if idx_dr + 1 < len(date_rows) else ws.max_row + 1
                for c in range(1, min(15, ws.max_column + 1), 2):
                    dt_val = ws.cell(dr, c).value
                    if dt_val is None:
                        continue
                    if isinstance(dt_val, (datetime.datetime, datetime.date)):
                        dt_date = dt_val.date() if isinstance(dt_val, datetime.datetime) else dt_val
                        # Handle Excel 1900-01-01 / 1900-01-02 rollover typed into Dec tab's Jan next-year cells
                        if is_dec_sheet and dt_date.year == 1900:
                            dt_date = datetime.date(primary_year + 1, 1, dt_date.day)
                    elif isinstance(dt_val, (int, float)) and is_dec_sheet and idx_dr == len(date_rows) - 1:
                        day_i = int(dt_val)
                        if 1 <= day_i <= 14:
                            dt_date = datetime.date(primary_year + 1, 1, day_i)
                        else:
                            continue
                    else:
                        continue

                    d_str = dt_date.strftime("%Y-%m-%d")
                    sh = ["A", "B", "C"][(dt_date - anchor_dt_local).days % 3]

                    for rr in range(dr + 1, min(next_dr, dr + 5)):
                        for cc in (c, c + 1):
                            if cc > ws.max_column:
                                continue
                            val = ws.cell(rr, cc).value
                            if val is None or str(val).strip() == "":
                                continue
                            s = re.sub(r"\s+", " ", str(val)).strip()
                            s_low = s.lower()
                            if any(k in s_low for k in LEAVE_CALENDAR_NON_LEAVE_KEYWORDS):
                                skipped_notes.append((d_str, s))
                                continue

                            leave_type = "Annual Leave"
                            start_t, end_t, hours = "0700", "0700", 24.0
                            flag_parts = []
                            work = s

                            m_time = re.search(r"\(?\s*(\d{2,4})\s*-\s*(\d{2,4})\s*\)?", work)
                            if m_time:
                                start_t = _norm_leave_hhmm(m_time.group(1))
                                end_t = _norm_leave_hhmm(m_time.group(2))
                                hours = calc_hours(start_t, end_t)
                                work = (work[:m_time.start()] + " " + work[m_time.end():]).strip()

                            m_type = re.search(r"\b(sl|pl|physical|mil|military|ul|union|bl|bereavement|med|medical)\b", work, re.I)
                            if m_type:
                                tok = m_type.group(1).lower()
                                tmap = {
                                    "sl": "Sick Leave", "pl": "Personal Leave", "physical": "NFPA Physical",
                                    "mil": "Military Leave", "military": "Military Leave",
                                    "ul": "Union Leave", "union": "Union Leave",
                                    "bl": "Bereavement Leave", "bereavement": "Bereavement Leave",
                                    "med": "Medical Leave", "medical": "Medical Leave",
                                }
                                leave_type = tmap[tok]
                                work = (work[:m_type.start()] + " " + work[m_type.end():]).strip()

                            m_num = re.search(r"\b(\d+(?:\.\d+)?)\s*$", work)
                            if m_num:
                                num_val = float(m_num.group(1))
                                work = work[:m_num.start()].strip()
                                if num_val >= 24.0:
                                    start_t, end_t, hours = "0700", "0700", 24.0
                                elif num_val <= 1.0:
                                    hours = num_val
                                    end_hr = int(7 + num_val) % 24
                                    start_t, end_t = "0700", f"{end_hr:02d}00"
                                    flag_parts.append(f"Check shorthand '{int(num_val) if num_val % 1 == 0 else num_val}'")
                                else:
                                    hours = num_val
                                    end_hr = int(7 + num_val) % 24
                                    start_t, end_t = "0700", f"{end_hr:02d}00"

                            matched_name, is_ok = resolve_leave_personnel_name(work, personnel_df_local, day_shift=sh)
                            if not is_ok:
                                flag_parts.append("Name not in Personnel")
                            if dt_date.year != primary_year:
                                flag_parts.append(f"{dt_date.year} rollover")

                            key = (d_str, matched_name, start_t, end_t)
                            if key in seen_keys:
                                continue
                            seen_keys.add(key)

                            parsed_rows.append({
                                "Import": True,
                                "Target_Date": d_str,
                                "Shift": sh,
                                "Name": matched_name,
                                "Leave_Type": leave_type,
                                "Start_Time": start_t,
                                "End_Time": end_t,
                                "Total_Hours": float(hours),
                                "Calendar_Text": s,
                                "Notes": "; ".join(flag_parts),
                            })
    else:
        # Flat table fallback (expects Date + Name columns)
        uploaded_file.seek(0)
        flat_df = pd.read_excel(uploaded_file)
        col_map = {str(c).strip().lower(): c for c in flat_df.columns}
        dt_col = col_map.get("target_date") or col_map.get("date")
        nm_col = col_map.get("name") or col_map.get("personnel")
        lt_col = col_map.get("leave_type") or col_map.get("type")
        st_col = col_map.get("start_time") or col_map.get("start")
        et_col = col_map.get("end_time") or col_map.get("end")
        hr_col = col_map.get("total_hours") or col_map.get("hours")
        if dt_col and nm_col:
            for _, row in flat_df.iterrows():
                if pd.isna(row[dt_col]) or pd.isna(row[nm_col]):
                    continue
                try:
                    dt_date = pd.to_datetime(row[dt_col]).date()
                except Exception:
                    continue
                d_str = dt_date.strftime("%Y-%m-%d")
                sh = ["A", "B", "C"][(dt_date - anchor_dt_local).days % 3]
                raw_n = str(row[nm_col]).strip()
                matched_name, is_ok = resolve_leave_personnel_name(raw_n, personnel_df_local, day_shift=sh)
                lt_val = str(row[lt_col]).strip() if (lt_col and pd.notna(row[lt_col])) else "Annual Leave"
                st_val = _norm_leave_hhmm(row[st_col]) if (st_col and pd.notna(row[st_col])) else "0700"
                et_val = _norm_leave_hhmm(row[et_col]) if (et_col and pd.notna(row[et_col])) else "0700"
                hr_val = float(row[hr_col]) if (hr_col and pd.notna(row[hr_col])) else calc_hours(st_val, et_val)
                parsed_rows.append({
                    "Import": True,
                    "Target_Date": d_str,
                    "Shift": sh,
                    "Name": matched_name,
                    "Leave_Type": lt_val,
                    "Start_Time": st_val,
                    "End_Time": et_val,
                    "Total_Hours": hr_val,
                    "Calendar_Text": raw_n,
                    "Notes": "" if is_ok else "Name not in Personnel",
                })

    parsed_rows.sort(key=lambda x: (x["Target_Date"], x["Name"], x["Start_Time"]))
    return parsed_rows, skipped_notes


RFD_2027_LEAVE_ENTRIES = [
    ('2027-01-01', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-01', 'McKee', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-02', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-02', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-04', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-07', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-09', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-10', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-12', 'Martin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-13', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-13', 'Ross', 'NFPA Physical', '0700', '0700', 24.0),
    ('2027-01-16', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-16', 'McKee', 'Personal Leave', '0700', '0700', 24.0),
    ('2027-01-19', 'Eagle', 'NFPA Physical', '0700', '0700', 24.0),
    ('2027-01-19', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-20', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-22', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-24', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-25', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-01-27', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-27', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-28', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-28', 'McNamara', 'Annual Leave', '1500', '0700', 16.0),
    ('2027-01-30', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-01-30', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-03', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-02-08', 'Martin', 'Annual Leave', '2100', '0700', 10.0),
    ('2027-02-09', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-02-10', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-10', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-12', 'Atkins', 'Sick Leave', '0700', '0700', 24.0),
    ('2027-02-13', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-13', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-14', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-14', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-15', 'Staggs', 'Annual Leave', '0700', '1500', 8.0),
    ('2027-02-16', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-16', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-17', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-17', 'Martin', 'Annual Leave', '1700', '0700', 14.0),
    ('2027-02-18', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-19', 'Proffitt', 'Annual Leave', '0700', '1500', 8.0),
    ('2027-02-20', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-21', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-21', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-23', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-27', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-02-28', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-04', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-04', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-05', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-07', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-07', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-08', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-10', 'Martin', 'Annual Leave', '1500', '0700', 16.0),
    ('2027-03-11', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-12', 'Blom', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-03-12', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-13', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-03-14', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-15', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-20', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-21', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-21', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-22', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-24', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-24', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-25', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-25', 'McNamara', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-25', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-26', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-26', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-26', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-27', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-27', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-28', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-28', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-29', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-29', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-03-30', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-01', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-01', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-04', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-04', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-10', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-11', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-15', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-16', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-17', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-17', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-18', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-18', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-20', 'Johnson', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-23', 'Johnson', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-24', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-24', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-25', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-04-25', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-01', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-04', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-07', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-08', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-09', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-09', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-14', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-14', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-15', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-15', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-16', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-17', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-18', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-19', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-19', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-21', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-21', 'Martin', 'Annual Leave', '0700', '1500', 8.0),
    ('2027-05-21', 'Mefford', 'Annual Leave', '1500', '2300', 8.0),
    ('2027-05-22', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-22', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-23', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-24', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-25', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-26', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-26', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-28', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-28', 'Finch', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-28', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-29', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-29', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-30', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-30', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-31', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-31', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-05-31', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-02', 'Martin', 'Annual Leave', '0700', '1100', 4.0),
    ('2027-06-05', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-06-05', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-07', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-07', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-07', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-08', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-08', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-09', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-09', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-10', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-10', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-10', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-11', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-11', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-12', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-13', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-13', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-14', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-14', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-15', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-15', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-16', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-16', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-17', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-17', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-18', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-18', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-18', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-19', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-19', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-20', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-20', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-21', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-22', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-22', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-23', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-23', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-24', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-25', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-25', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-26', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-26', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-27', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-28', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-29', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-30', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-06-30', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-01', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-02', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-02', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-03', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-03', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-04', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-04', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-05', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-06', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-06', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-06', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-12', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-12', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-13', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-14', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-07-14', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-15', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-15', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-16', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-16', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-17', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-07-17', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-18', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-18', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-19', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-19', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-20', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-07-20', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-21', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-21', 'Staggs', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-22', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-22', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-23', 'Lambert', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-23', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-24', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-24', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-25', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-25', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-26', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-26', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-27', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-28', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-28', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-29', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-29', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-30', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-31', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-07-31', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-01', 'Roach M', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-02', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-04', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-06', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-06', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-07', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-08-07', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-08', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-10', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-12', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-13', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-13', 'Martin', 'Annual Leave', '0700', '1100', 4.0),
    ('2027-08-15', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-15', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-16', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-16', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-17', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-18', 'Napier', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-19', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-19', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-20', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-21', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-21', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-22', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-28', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-08-28', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-03', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-04', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-04', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-05', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-05', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-06', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-07', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-09', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-09', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-10', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-10', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-11', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-11', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-12', 'Lambert', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-09-13', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-16', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-18', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-18', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-21', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-22', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-25', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-09-28', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-02', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-04', 'Hurst', 'Annual Leave', '0700', '2300', 16.0),
    ('2027-10-05', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-06', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-08', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-08', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-09', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-09', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-11', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-12', 'Rickord', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-12', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-13', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-14', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-14', 'McNamara', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-14', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-15', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-15', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-17', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-17', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-20', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-20', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-21', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-23', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-23', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-26', 'Johnson', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-28', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-29', 'Johnson', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-29', 'Napier', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-30', 'Martin', 'Annual Leave', '1500', '0700', 16.0),
    ('2027-10-30', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-10-31', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-01', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-03', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-06', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-09', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-10', 'Napier', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-11', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-11', 'McNamara', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-11', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-12', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-12', 'Ross', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-13', 'Conrad', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-13', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-17', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-20', 'Martin', 'Annual Leave', '0700', '1900', 12.0),
    ('2027-11-20', 'Mefford', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-22', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-22', 'Roach P', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-24', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-24', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-25', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-25', 'McNamara', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-25', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-25', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-26', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-26', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-26', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-27', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-27', 'Slonaker', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-28', 'Moeller', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-28', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-11-30', 'Guilliams', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-03', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-05', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-06', 'Bisset II', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-17', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-19', 'Napier', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-20', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-22', 'Proffitt', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-22', 'Riley', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-23', 'Martin', 'Annual Leave', '0700', '1100', 4.0),
    ('2027-12-23', 'Schaefer', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-24', 'Eagle', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-24', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-25', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-25', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-26', 'Buzzard', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-26', 'Downing', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-27', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-28', 'Blom', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-28', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-28', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-29', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-29', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-30', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-31', 'Garver', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-31', 'McJunkin', 'Annual Leave', '0700', '0700', 24.0),
    ('2027-12-31', 'Moore', 'Annual Leave', '0700', '0700', 24.0),
    ('2028-01-01', 'Elswick', 'Annual Leave', '0700', '0700', 24.0),
    ('2028-01-01', 'Payne', 'Annual Leave', '0700', '0700', 24.0),
    ('2028-01-02', 'Hurst', 'Annual Leave', '0700', '0700', 24.0),
]


def clean_display_name(name_str):
    if not name_str:
        return ""
    return (
        str(name_str)
        .replace(" (Trade)", "")
        .replace(" (OT)", "")
        .replace(" (Guard)", "")
        .strip()
    )


def time_to_shift_hr(t_str):
    try:
        t_str = str(t_str).replace(":", "").strip()
        if len(t_str) == 3:
            t_str = "0" + t_str
        if len(t_str) < 4:
            return 0.0
        h = int(t_str[:2])
        m = int(t_str[2:])
        val = h + (m / 60.0)
        if val < 7.0:
            val += 24.0
        return val - 7.0
    except Exception:
        return 0.0


def calc_hours(start_str, end_str):
    try:
        s, e = int(str(start_str).replace(":", "").strip()), int(str(end_str).replace(":", "").strip())
        s_dec = (s // 100) + ((s % 100) / 60.0)
        e_dec = (e // 100) + ((e % 100) / 60.0)
        if e_dec <= s_dec:
            e_dec += 24.0
        return round(e_dec - s_dec, 1)
    except Exception:
        return 0.0


def parse_time(start_str, end_str, hrs, is_absence=True):
    """
    Determines whether an entry affects the AM block (0700-1500, 8h) and/or PM block (1500-0700, 16h).
    Prevents short mid-day leaves (e.g., 1300-1700) from wiping a firefighter off both AM and PM rosters
    for the entire 24-hour shift.
    """
    try:
        hrs_val = float(hrs)
    except Exception:
        hrs_val = 24.0

    if hrs_val >= 24.0:
        return True, True

    try:
        s_hr = time_to_shift_hr(start_str)
        e_hr = time_to_shift_hr(end_str)
        if e_hr <= s_hr:
            e_hr = min(24.0, s_hr + hrs_val) if hrs_val > 0 else 24.0

        am_overlap = max(0.0, min(8.0, e_hr) - max(0.0, s_hr))
        pm_overlap = max(0.0, min(24.0, e_hr) - max(8.0, s_hr))

        if am_overlap > 0 and pm_overlap == 0:
            return True, False
        if pm_overlap > 0 and am_overlap == 0:
            return False, True

        if am_overlap > 0 and pm_overlap > 0:
            if is_absence and hrs_val < 12.0:
                if am_overlap >= 4.0 and pm_overlap >= 4.0:
                    return True, True
                elif am_overlap >= pm_overlap:
                    return True, False
                else:
                    return False, True
            return True, True

        return True, True
    except Exception:
        return True, True


def is_admin_pm_active(person_row, weekday_int, check_date_str=None):
    """
    Evaluates whether an Admin schedule member works the PM block (24-hour shift day)
    using the data-driven admin_24h_day column, with date-aware handling for AC McNamara's
    permanent move from Tuesday to Thursday effective 2027-01-14.
    """
    if str(person_row.get('shift', '')).upper() != 'ADMIN':
        return True

    admin_day = str(person_row.get('admin_24h_day', '') or '').strip()
    name = str(person_row.get('name', '')).strip()

    # Date-aware permanent schedule transition for AC McNamara effective 2027-01-14:
    # Before 2027-01-14 -> Tuesday; on/after 2027-01-14 -> Thursday (preserves any explicit override to another weekday or None)
    if name.lower() == 'mcnamara' and check_date_str:
        c_dt_s = str(check_date_str).strip()[:10]
        if admin_day in ('Tuesday', 'Thursday', '', 'nan', 'NaN'):
            admin_day = 'Thursday' if c_dt_s >= MCNAMARA_THU_EFFECTIVE_DATE else 'Tuesday'

    if not admin_day or admin_day in ['None', 'nan', 'NaN']:
        if name == 'Garver':
            admin_day = 'Wednesday'
        elif name == 'McNamara':
            if check_date_str and str(check_date_str).strip()[:10] >= MCNAMARA_THU_EFFECTIVE_DATE:
                admin_day = 'Thursday'
            else:
                admin_day = 'Tuesday'
        else:
            return False

    if admin_day in WEEKDAY_NAMES:
        return weekday_int == WEEKDAY_NAMES.index(admin_day)
    return False


# --- 1. DATABASE INITIALIZATION & MULTI-ADMIN AUTHENTICATION ---


# --- 2. POSTGRES DATABASE CLOUD CONNECTION & CACHED INITIALIZATION ---
MASTER_CERT_DATA = [{'first_name': 'Dennis', 'last_name': 'Atkins', 'hire_date': '1998-07-06', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': False}, {'first_name': 'Robert', 'last_name': 'Bissett', 'hire_date': '2011-01-16', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Lucas', 'last_name': 'Blom', 'hire_date': '2008-08-31', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Stephen', 'last_name': 'Buzzard', 'hire_date': '2000-12-04', 'emr': False, 'emt': False, 'paramedic': True, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}, {'first_name': 'Brian', 'last_name': 'Conrad', 'hire_date': '2003-07-29', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Dusty', 'last_name': 'Downing', 'hire_date': '2000-03-12', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Dane', 'last_name': 'Eagle', 'hire_date': '2023-06-20', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Aaron', 'last_name': 'Elswick', 'hire_date': '2007-08-20', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Kenneth', 'last_name': 'Finch', 'hire_date': '2000-12-04', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': True, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}, {'first_name': 'Zachary', 'last_name': 'Garber', 'hire_date': '2021-03-29', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Lewis', 'last_name': 'Garver', 'hire_date': '1998-07-06', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Jon', 'last_name': 'Guilliams', 'hire_date': '2004-08-09', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Christopher', 'last_name': 'Hurst', 'hire_date': '2009-07-05', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Gideon', 'last_name': 'Johnson', 'hire_date': '2026-04-06', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'John', 'last_name': 'Klaus', 'hire_date': '1994-08-07', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Erik', 'last_name': 'Lambert', 'hire_date': '2007-09-21', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Danny', 'last_name': 'Lee', 'hire_date': '2012-01-15', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': False}, {'first_name': 'Derek', 'last_name': 'Lotz', 'hire_date': None, 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'John', 'last_name': 'Martin', 'hire_date': '2025-10-06', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': True, 'instructor_2': True, 'instructor_3': True, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}, {'first_name': 'Dennis', 'last_name': 'McJunkin', 'hire_date': '1998-07-06', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': True, 'instructor_2': True, 'instructor_3': True, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}, {'first_name': 'Christopher', 'last_name': 'McKee', 'hire_date': '2000-03-13', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Kevin', 'last_name': 'McNamara', 'hire_date': '2005-06-13', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Jacob', 'last_name': 'Mefford', 'hire_date': '2020-01-20', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'James', 'last_name': 'Moeller', 'hire_date': '2000-02-13', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Matthew', 'last_name': 'Moore', 'hire_date': '2000-12-04', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Jerry', 'last_name': 'Napier', 'hire_date': '2025-09-07', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': "O'Neal", 'last_name': 'Payne', 'hire_date': '2020-03-01', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Douglas', 'last_name': 'Proffitt', 'hire_date': '2004-07-11', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Scott', 'last_name': 'Rickord', 'hire_date': '2002-12-30', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': False, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Michael', 'last_name': 'Riley', 'hire_date': '2020-01-12', 'emr': False, 'emt': False, 'paramedic': True, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Matthew', 'last_name': 'Roach', 'hire_date': '1994-08-07', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': False}, {'first_name': 'Paul', 'last_name': 'Roach', 'hire_date': '2005-11-13', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': True, 'instructor_1': True, 'instructor_2': True, 'instructor_3': True, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}, {'first_name': 'Michael', 'last_name': 'Ross', 'hire_date': '2004-06-27', 'emr': True, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': True, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Adam', 'last_name': 'Schaefer', 'hire_date': '2025-06-30', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': False, 'officer_4': False}, {'first_name': 'Chad', 'last_name': 'Slonaker', 'hire_date': '2008-07-21', 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': False, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': False}, {'first_name': 'Jakob', 'last_name': 'Staggs', 'hire_date': '2025-07-25', 'emr': False, 'emt': True, 'paramedic': False, 'inspector_1': False, 'inspector_2': False, 'inspector_3': False, 'instructor_1': True, 'instructor_2': False, 'instructor_3': False, 'officer_1': False, 'officer_2': False, 'officer_3': False, 'officer_4': False}, {'first_name': 'Mark', 'last_name': 'White', 'hire_date': None, 'emr': False, 'emt': False, 'paramedic': False, 'inspector_1': True, 'inspector_2': True, 'inspector_3': False, 'instructor_1': True, 'instructor_2': True, 'instructor_3': True, 'officer_1': True, 'officer_2': True, 'officer_3': True, 'officer_4': True}]


def match_cert_record(db_name, db_shift, records):
    """
    Matches a Personnel row (Name, Shift) from the database to a record from the
    Certifications spreadsheet. Handles last-name-only, full names, initials,
    spelling variations (O'Neal vs O'Neil), and duplicate last names (Matthew vs Paul Roach).
    """
    clean = str(db_name).strip().lower()
    clean_no_punct = clean.replace(".", "").replace(",", "").replace("'", "").strip()
    shift_up = str(db_shift or "").strip().upper()

    # Special disambiguation for Roach (Matthew Roach vs Paul Roach)
    if "roach" in clean_no_punct:
        for r in records:
            if r["last_name"].lower() != "roach":
                continue
            fn = r["first_name"].lower()
            if fn == "matthew" and (
                clean_no_punct in ["m roach", "matthew roach", "matt roach", "roach m", "roach matthew", "roach matt"]
                or (clean_no_punct == "roach" and shift_up == "B")
            ):
                return r
            if fn == "paul" and (
                clean_no_punct in ["p roach", "paul roach", "roach p", "roach paul"]
                or (clean_no_punct == "roach" and shift_up != "B")
            ):
                return r
        return None

    for r in records:
        first = r["first_name"].strip().lower()
        last = r["last_name"].strip().lower()
        first_np = first.replace("'", "").replace(".", "")
        last_np = last.replace("'", "").replace(".", "")
        f_init = first_np[0] if first_np else ""

        candidates = {
            last,
            last_np,
            f"{first} {last}",
            f"{first_np} {last_np}",
            f"{f_init} {last_np}",
            f"{last_np} {first_np}",
            f"{last_np} {f_init}",
        }
        # Handle O'Neal / O'Neil Payne & Bisset II / Bissett variations
        if last_np == "payne":
            candidates.update({"oneil payne", "oneal payne", "o payne", "payne"})
        if last_np == "bissett":
            candidates.update({"bisset", "bisset ii", "bissett ii", "robert bisset", "robert bisset ii", "robert bissett ii"})

        if clean_no_punct in candidates or last_np in clean_no_punct.split():
            return r

    return None


def sync_personnel_certifications(conn, records=None):
    """
    Updates existing Personnel rows in Postgres with Hire_Date and all certification flags
    (EMR, EMT, Paramedic, Inspector 1-3, Instructor 1-3, Officer 1-4) from records.
    Returns the number of updated personnel rows.
    """
    if records is None:
        records = MASTER_CERT_DATA

    df_p = pd.read_sql("SELECT id, Name, Shift, Hire_Date FROM Personnel", conn)
    if df_p.empty:
        return 0

    df_p.columns = [c.lower() for c in df_p.columns]
    updated_count = 0

    with conn.cursor() as c:
        for _, row in df_p.iterrows():
            p_id = int(row['id'])
            db_name = row['name']
            db_shift = row.get('shift', '')
            curr_hire = row.get('hire_date', '2020-01-01')

            matched = match_cert_record(db_name, db_shift, records)
            if not matched:
                continue

            new_hire = matched["hire_date"] if matched.get("hire_date") else (curr_hire or '2020-01-01')

            c.execute(
                """UPDATE Personnel SET
                    Hire_Date = %s,
                    EMR = %s,
                    EMT = %s,
                    Paramedic = %s,
                    Inspector = %s,
                    Inspector_2 = %s,
                    Inspector_3 = %s,
                    Instructor = %s,
                    Instructor_2 = %s,
                    Instructor_3 = %s,
                    Officer_1 = %s,
                    Officer_2 = %s,
                    Officer_3 = %s,
                    Officer_4 = %s
                WHERE id = %s""",
                (
                    new_hire,
                    bool(matched["emr"]),
                    bool(matched["emt"]),
                    bool(matched["paramedic"]),
                    bool(matched["inspector_1"]),
                    bool(matched["inspector_2"]),
                    bool(matched["inspector_3"]),
                    bool(matched["instructor_1"]),
                    bool(matched["instructor_2"]),
                    bool(matched["instructor_3"]),
                    bool(matched["officer_1"]),
                    bool(matched["officer_2"]),
                    bool(matched["officer_3"]),
                    bool(matched["officer_4"]),
                    p_id
                )
            )
            updated_count += 1

    conn.commit()
    return updated_count


def invalidate_app_caches():
    """Clears all @st.cache_data caches and bumps the in-session forecast version so UI sees DB writes immediately."""
    try:
        st.cache_data.clear()
    except Exception:
        pass
    try:
        st.session_state["_data_cache_rev"] = st.session_state.get("_data_cache_rev", 0) + 1
        st.session_state.pop("_forecast_cache", None)
    except Exception:
        pass


class _PooledConnectionProxy:
    """Wraps a psycopg2 connection so `.close()` returns it cleanly to the ThreadedConnectionPool and `.commit()` invalidates stale caches."""
    def __init__(self, raw_conn, parent_pool, clear_cache_on_commit=True):
        self._conn = raw_conn
        self._pool = parent_pool
        self._returned = False
        self._clear_cache = clear_cache_on_commit

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def commit(self):
        res = self._conn.commit()
        if self._clear_cache:
            invalidate_app_caches()
        return res

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        if self._returned:
            return
        self._returned = True
        if self._pool is None:
            try:
                self._conn.close()
            except Exception:
                pass
            return
        try:
            if getattr(self._conn, "closed", 1) == 0:
                self._conn.rollback()
                self._pool.putconn(self._conn)
            else:
                self._pool.putconn(self._conn, close=True)
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            try:
                self._conn.rollback()
            except Exception:
                pass
        self.close()
        return False


@st.cache_resource
def _get_pg_pool():
    return pg_pool.ThreadedConnectionPool(
        minconn=1,
        maxconn=5,
        dsn=DB_URI,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5
    )


def get_db_connection():
    """Fetches a live, health-checked Postgres connection from the cached pool (eliminates per-query SSL handshake overhead)."""
    try:
        pool_obj = _get_pg_pool()
        raw_conn = pool_obj.getconn()
        try:
            if getattr(raw_conn, "closed", 1) != 0:
                raise psycopg2.InterfaceError("Stale pooled connection")
            with raw_conn.cursor() as hc_cur:
                hc_cur.execute("SELECT 1")
            raw_conn.rollback()
            return _PooledConnectionProxy(raw_conn, pool_obj)
        except Exception:
            try:
                pool_obj.putconn(raw_conn, close=True)
            except Exception:
                pass
            fresh_conn = pool_obj.getconn()
            return _PooledConnectionProxy(fresh_conn, pool_obj)
    except Exception:
        return _PooledConnectionProxy(psycopg2.connect(DB_URI), None)


# --- AUTO SHIFT-UP ENGINE ---
def recalculate_ff_seniority():
    conn_rec = get_db_connection()
    try:
        df_rec = pd.read_sql("SELECT * FROM Personnel", conn_rec)
        df_rec.columns = [c.lower() for c in df_rec.columns]
        df_rec['hire_date'] = df_rec['hire_date'].fillna('2020-01-01')
        if 'tie_breaker' not in df_rec.columns:
            df_rec['tie_breaker'] = 9999
        else:
            df_rec['tie_breaker'] = pd.to_numeric(df_rec['tie_breaker'], errors='coerce').fillna(9999).astype(int)

        ffs = df_rec[df_rec['seniority'] > 10].copy()
        ffs = ffs.sort_values(by=['hire_date', 'tie_breaker', 'seniority', 'id'], ascending=[True, True, True, True])

        updates = []
        current_sen = 11
        for _, row in ffs.iterrows():
            updates.append((current_sen, int(row['id'])))
            current_sen += 1

        if updates:
            with conn_rec.cursor() as cur:
                cur.executemany("UPDATE Personnel SET Seniority = %s WHERE id = %s", updates)
            conn_rec.commit()
    finally:
        conn_rec.close()


@st.cache_resource
def init_db(_schema_v=14):
    conn = get_db_connection()
    try:
        with conn.cursor() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS ARO_Watch (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Watch_Period TEXT, Name TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Shift_Trades_V3 (
                id SERIAL PRIMARY KEY, Date_1 TEXT, Name_1 TEXT, Date_2 TEXT, Name_2 TEXT,
                Start_Time TEXT, End_Time TEXT, Total_Hours REAL
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Position_Log (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Name TEXT, Position TEXT, Hours REAL
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Manual_Overrides (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Name TEXT, Seat TEXT, Period TEXT DEFAULT 'FULL'
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Personnel (
                id SERIAL PRIMARY KEY,
                Name TEXT, Seniority INTEGER, Core_Manning BOOLEAN, Schedule TEXT, Shift TEXT,
                Officer_1 BOOLEAN DEFAULT FALSE, Officer_2 BOOLEAN DEFAULT FALSE,
                Officer_3 BOOLEAN DEFAULT FALSE, Officer_4 BOOLEAN DEFAULT FALSE,
                Inspector BOOLEAN DEFAULT FALSE, Inspector_2 BOOLEAN DEFAULT FALSE, Inspector_3 BOOLEAN DEFAULT FALSE,
                Instructor BOOLEAN DEFAULT FALSE, Instructor_2 BOOLEAN DEFAULT FALSE, Instructor_3 BOOLEAN DEFAULT FALSE,
                EMR BOOLEAN DEFAULT FALSE, EMT BOOLEAN DEFAULT FALSE, Paramedic BOOLEAN DEFAULT FALSE,
                Hire_Date TEXT DEFAULT '2020-01-01', Tie_Breaker INTEGER DEFAULT 9999,
                Admin_24h_Day TEXT DEFAULT 'None',
                Staffs_Trucks BOOLEAN DEFAULT TRUE,
                Seat_Restriction TEXT DEFAULT 'None',
                Restriction_Note TEXT DEFAULT '',
                Start_Date TEXT DEFAULT ''
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Leave_Ledger (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Name TEXT, Leave_Type TEXT,
                Start_Time TEXT, End_Time TEXT, Total_Hours REAL
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Overtime_Log (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Name TEXT, OT_Type TEXT,
                Start_Time TEXT, End_Time TEXT, Total_Hours REAL
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Station_Events (
                id SERIAL PRIMARY KEY, Target_Date TEXT, Event_Type TEXT, Description TEXT,
                Start_Time TEXT, End_Time TEXT, Instructor TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Overtime_Buckets (
                Name TEXT PRIMARY KEY, Seniority INTEGER, Shift TEXT, Current_Hours REAL, Contact TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS OT_Archive (
                id SERIAL PRIMARY KEY, Archive_Stamp TEXT, Notes TEXT, Name TEXT,
                Start_Hours REAL, Hours_Applied REAL, Status TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Apparatus (
                Rig_Name TEXT PRIMARY KEY, Status TEXT,
                OOS_Start_Date TEXT DEFAULT '', OOS_End_Date TEXT DEFAULT ''
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Apparatus_OOS_Log (
                id SERIAL PRIMARY KEY,
                Rig_Name TEXT NOT NULL,
                Status TEXT NOT NULL,
                Start_Date TEXT NOT NULL,
                End_Date TEXT DEFAULT '',
                Notes TEXT DEFAULT '',
                Created_By TEXT DEFAULT '',
                Created_At TEXT DEFAULT ''
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS System_Migrations (
                Migration_Key TEXT PRIMARY KEY, Applied_At TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Admin_Users (
                Admin_Name TEXT PRIMARY KEY,
                Pin_Code TEXT NOT NULL,
                Role TEXT DEFAULT 'Shift Officer',
                Active BOOLEAN DEFAULT TRUE,
                Created_At TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Audit_Log (
                id SERIAL PRIMARY KEY,
                Timestamp_ET TEXT,
                Admin_Name TEXT,
                Action_Type TEXT,
                Target_Date TEXT,
                Details TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Daily_Notes (
                Target_Date TEXT PRIMARY KEY,
                Notes_Text TEXT,
                Updated_By TEXT,
                Updated_At TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Extra_Station_Details (
                id SERIAL PRIMARY KEY,
                Target_Date TEXT,
                Task TEXT,
                Assigned_To TEXT,
                Created_By TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Recurring_Reminders (
                id SERIAL PRIMARY KEY,
                Title TEXT,
                Rule_Type TEXT,
                Day_Val INTEGER DEFAULT 1,
                Weekday_Val TEXT DEFAULT 'Monday',
                Display_Section TEXT DEFAULT 'Station Details',
                Assigned_To TEXT DEFAULT 'All On-Duty Crew',
                Active BOOLEAN DEFAULT TRUE,
                Created_By TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS Shift_Transfers (
                id SERIAL PRIMARY KEY,
                Name TEXT NOT NULL,
                Old_Shift TEXT,
                New_Shift TEXT NOT NULL,
                Old_Schedule TEXT,
                New_Schedule TEXT NOT NULL,
                Effective_Date TEXT NOT NULL,
                Applied BOOLEAN DEFAULT FALSE,
                Notes TEXT DEFAULT '',
                Created_By TEXT DEFAULT '',
                Created_At TEXT DEFAULT ''
            )""")

            # Ensure backward-compatible schema migrations for existing Personnel tables
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Officer_1 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Officer_2 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Officer_3 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Officer_4 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Inspector BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Inspector_2 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Inspector_3 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Instructor BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Instructor_2 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Instructor_3 BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS EMR BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS EMT BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Paramedic BOOLEAN DEFAULT FALSE")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Hire_Date TEXT DEFAULT '2020-01-01'")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Tie_Breaker INTEGER DEFAULT 9999")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Admin_24h_Day TEXT DEFAULT 'None'")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Staffs_Trucks BOOLEAN DEFAULT TRUE")
            c.execute("UPDATE Personnel SET Staffs_Trucks = TRUE WHERE Staffs_Trucks IS NULL")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Seat_Restriction TEXT DEFAULT 'None'")
            c.execute("UPDATE Personnel SET Seat_Restriction = 'None' WHERE Seat_Restriction IS NULL OR Seat_Restriction = ''")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Restriction_Note TEXT DEFAULT ''")
            c.execute("UPDATE Personnel SET Restriction_Note = '' WHERE Restriction_Note IS NULL")
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS Start_Date TEXT DEFAULT ''")
            c.execute("UPDATE Personnel SET Start_Date = '' WHERE Start_Date IS NULL")
            # Non-destructive PK migration for existing Personnel table
            c.execute("ALTER TABLE Personnel ADD COLUMN IF NOT EXISTS id SERIAL")
            c.execute("UPDATE Personnel SET id = DEFAULT WHERE id IS NULL")
            c.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'personnel'::regclass AND contype = 'p'
                    ) THEN
                        ALTER TABLE Personnel ADD PRIMARY KEY (id);
                    END IF;
                END
                $$;
            """)
            c.execute("SELECT setval(pg_get_serial_sequence('personnel', 'id'), coalesce(max(id), 1), max(id) IS NOT null) FROM Personnel")
            for rls_tbl in ("public.Shift_Transfers", "public.Apparatus_OOS_Log"):
                try:
                    c.execute(f"ALTER TABLE {rls_tbl} ENABLE ROW LEVEL SECURITY")
                except Exception:
                    pass
            c.execute("ALTER TABLE Manual_Overrides ADD COLUMN IF NOT EXISTS Period TEXT DEFAULT 'FULL'")
            c.execute("UPDATE Manual_Overrides SET Period = 'FULL' WHERE Period IS NULL")

            # Migrate legacy hardcoded Admin 24h days if not set yet
            c.execute("UPDATE Personnel SET Admin_24h_Day = 'Wednesday' WHERE Name = 'Garver' AND (Admin_24h_Day IS NULL OR Admin_24h_Day = 'None')")
            c.execute("UPDATE Personnel SET Admin_24h_Day = 'Tuesday' WHERE Name = 'McNamara' AND (Admin_24h_Day IS NULL OR Admin_24h_Day = 'None')")

            # Seed / Ensure Chief White is configured as ADMIN and does not staff trucks by default
            c.execute("SELECT COUNT(*) FROM System_Migrations WHERE Migration_Key = 'seed_chief_white_v1'")
            if c.fetchone()[0] == 0:
                c.execute("SELECT COUNT(*) FROM Personnel WHERE LOWER(Name) IN ('white', 'mark white', 'chief white')")
                if c.fetchone()[0] == 0:
                    c.execute(
                        """INSERT INTO Personnel (
                            Name, Seniority, Core_Manning, Schedule, Shift,
                            Officer_1, Officer_2, Officer_3, Officer_4,
                            Inspector, Inspector_2, Inspector_3,
                            Instructor, Instructor_2, Instructor_3,
                            EMR, EMT, Paramedic,
                            Hire_Date, Tie_Breaker, Admin_24h_Day, Staffs_Trucks
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (
                            'White', 1, False, 'Admin', 'ADMIN',
                            True, True, True, True,
                            True, True, False,
                            True, True, True,
                            False, False, False,
                            '1998-01-01', 1, 'None', False
                        )
                    )
                else:
                    c.execute("UPDATE Personnel SET Shift = 'ADMIN', Schedule = 'Admin', Core_Manning = FALSE, Staffs_Trucks = FALSE WHERE LOWER(Name) IN ('white', 'mark white', 'chief white')")
                c.execute(
                    "INSERT INTO System_Migrations (Migration_Key, Applied_At) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    ('seed_chief_white_v1', get_station_timestamp_str())
                )

            # Seed Default 1st-of-Month Recurring Reminders if table is empty
            c.execute("SELECT COUNT(*) FROM System_Migrations WHERE Migration_Key = 'seed_recurring_reminders_v1'")
            if c.fetchone()[0] == 0:
                c.execute("SELECT COUNT(*) FROM Recurring_Reminders")
                if c.fetchone()[0] == 0:
                    default_reminders = [
                        ("Vehicle Mileage & Engine Hours", "Monthly (Day of Month)", 1, "Monday", "Station Details", "All Drivers", True, "System Default"),
                        ("Check Airpacks (SCBA Monthly Inspection)", "Monthly (Day of Month)", 1, "Monday", "Station Details", "All On-Duty Crew", True, "System Default")
                    ]
                    c.executemany(
                        """INSERT INTO Recurring_Reminders
                           (Title, Rule_Type, Day_Val, Weekday_Val, Display_Section, Assigned_To, Active, Created_By)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                        default_reminders
                    )
                c.execute(
                    "INSERT INTO System_Migrations (Migration_Key, Applied_At) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    ('seed_recurring_reminders_v1', get_station_timestamp_str())
                )

            # Add date-bounded columns to existing Apparatus table & migrate any currently OOS rigs safely
            c.execute("ALTER TABLE Apparatus ADD COLUMN IF NOT EXISTS OOS_Start_Date TEXT DEFAULT ''")
            c.execute("ALTER TABLE Apparatus ADD COLUMN IF NOT EXISTS OOS_End_Date TEXT DEFAULT ''")
            c.execute("UPDATE Apparatus SET OOS_Start_Date = '' WHERE OOS_Start_Date IS NULL")
            c.execute("UPDATE Apparatus SET OOS_End_Date = '' WHERE OOS_End_Date IS NULL")

            # Seed Default Apparatus if Blank
            c.execute("SELECT COUNT(*) FROM Apparatus")
            if c.fetchone()[0] == 0:
                default_rigs = [
                    ("CH-222", "In Service"), ("R-221", "In Service"), ("E-221", "In Service"), ("Tanker", "In Service"),
                    ("Crash-1", "In Service"), ("Crash-3", "In Service"), ("Crash-4", "In Service"), ("Crash-8", "In Service"), ("ARO", "In Service")
                ]
                c.executemany("INSERT INTO Apparatus (Rig_Name, Status) VALUES (%s, %s)", default_rigs)

            # One-time migration: ensure any rig currently marked OOS in Apparatus has a date-bounded Apparatus_OOS_Log entry starting today
            c.execute("SELECT COUNT(*) FROM System_Migrations WHERE Migration_Key = 'apparatus_oos_log_v1'")
            if c.fetchone()[0] == 0:
                today_m_str = get_station_today().strftime("%Y-%m-%d")
                now_m_ts = get_station_timestamp_str()
                c.execute("SELECT Rig_Name, Status, OOS_Start_Date, OOS_End_Date FROM Apparatus WHERE Status != 'In Service'")
                for r_nm, r_st, r_sd, r_ed in c.fetchall():
                    eff_sd = str(r_sd or "").strip() or today_m_str
                    eff_ed = str(r_ed or "").strip()
                    c.execute("UPDATE Apparatus SET OOS_Start_Date = %s WHERE Rig_Name = %s AND (OOS_Start_Date IS NULL OR OOS_Start_Date = '')", (eff_sd, r_nm))
                    c.execute("SELECT COUNT(*) FROM Apparatus_OOS_Log WHERE Rig_Name = %s AND (End_Date IS NULL OR End_Date = '' OR End_Date >= %s)", (r_nm, eff_sd))
                    if c.fetchone()[0] == 0:
                        c.execute(
                            "INSERT INTO Apparatus_OOS_Log (Rig_Name, Status, Start_Date, End_Date, Notes, Created_By, Created_At) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (r_nm, r_st, eff_sd, eff_ed, "Migrated active OOS status", "System Migration", now_m_ts)
                        )
                c.execute(
                    "INSERT INTO System_Migrations (Migration_Key, Applied_At) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    ('apparatus_oos_log_v1', now_m_ts)
                )

            # Seed Master Admin in Admin_Users if table is empty (only if ADMIN_PIN secret is configured)
            c.execute("SELECT COUNT(*) FROM Admin_Users")
            if c.fetchone()[0] == 0 and ADMIN_PIN:
                c.execute(
                    "INSERT INTO Admin_Users (Admin_Name, Pin_Code, Role, Active, Created_At) VALUES (%s, %s, %s, %s, %s)",
                    ("Lambert (Master)", hash_pin(ADMIN_PIN), "Full Admin", True, get_station_timestamp_str())
                )

            # Transparent upgrade: hash any existing plaintext PINs in Admin_Users without locking out any officer
            c.execute("SELECT Admin_Name, Pin_Code FROM Admin_Users")
            for adm_n, raw_p in c.fetchall():
                if raw_p and not is_hashed_pin(raw_p):
                    c.execute(
                        "UPDATE Admin_Users SET Pin_Code = %s WHERE Admin_Name = %s",
                        (hash_pin(raw_p), adm_n)
                    )

            # Clean up any future-dated Position_Log rows left over from legacy manual projections
            today_cleanup_str = get_station_today().strftime("%Y-%m-%d")
            c.execute("DELETE FROM Position_Log WHERE Target_Date >= %s", (today_cleanup_str,))

            # Check if master certification sheet sync has been applied
            c.execute("SELECT COUNT(*) FROM System_Migrations WHERE Migration_Key = 'cert_sheet_sync_v1'")
            already_synced = (c.fetchone()[0] > 0)

        conn.commit()

        if not already_synced:
            sync_personnel_certifications(conn, MASTER_CERT_DATA)
            with conn.cursor() as c:
                c.execute(
                    "INSERT INTO System_Migrations (Migration_Key, Applied_At) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    ("cert_sheet_sync_v1", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                )
            conn.commit()
    finally:
        conn.close()
    recalculate_ff_seniority()
    return True


init_db()


@st.cache_data(ttl=30, show_spinner=False)
def load_admin_users_cached():
    conn_c = get_db_connection()
    try:
        df = pd.read_sql("SELECT * FROM Admin_Users", conn_c)
        df.columns = [c.lower() for c in df.columns] if not df.empty else ["admin_name", "pin_code", "role", "active", "created_at"]
        return df
    finally:
        conn_c.close()


@st.cache_data(ttl=30, show_spinner=False)
def load_core_station_data_cached(station_today_str_key):
    """
    Loads all core operational tables once per 30-second TTL (or until any DB commit invalidates the cache)
    instead of running 16+ full-table SQL queries and redundant DELETE writes on every single click.
    Also applies any due shift transfers or expired OOS statuses once when detected.
    """
    conn_c = get_db_connection()
    try:
        shift_tr_df = pd.read_sql("SELECT * FROM Shift_Transfers ORDER BY Effective_Date ASC, id ASC", conn_c)
        shift_tr_df.columns = [c.lower() for c in shift_tr_df.columns] if not shift_tr_df.empty else ["id", "name", "old_shift", "new_shift", "old_schedule", "new_schedule", "effective_date", "applied", "notes", "created_by", "created_at"]

        did_housekeeping_write = False
        if not shift_tr_df.empty:
            due_trs = shift_tr_df[
                (shift_tr_df['applied'] == False)
                & (shift_tr_df['effective_date'].astype(str) <= station_today_str_key)
            ]
            if not due_trs.empty:
                with conn_c.cursor() as c_tr:
                    for _, tr in due_trs.iterrows():
                        tr_name = str(tr['name']).strip()
                        tr_new_shift = str(tr['new_shift']).strip()
                        tr_new_sched = str(tr['new_schedule']).strip()
                        tr_old_shift = str(tr.get('old_shift', '') or '').strip()
                        tr_eff = str(tr['effective_date']).strip()
                        c_tr.execute("UPDATE Personnel SET Shift = %s, Schedule = %s WHERE Name = %s", (tr_new_shift, tr_new_sched, tr_name))
                        if tr_new_shift in ("A", "B", "C"):
                            c_tr.execute("UPDATE Overtime_Buckets SET Shift = %s WHERE Name = %s", (tr_new_shift, tr_name))
                        c_tr.execute("UPDATE Shift_Transfers SET Applied = TRUE WHERE id = %s", (int(tr['id']),))
                        c_tr.execute(
                            "INSERT INTO Audit_Log (Timestamp_ET, Admin_Name, Action_Type, Target_Date, Details) VALUES (%s, %s, %s, %s, %s)",
                            (
                                get_station_timestamp_str(),
                                "System Auto-Transfer",
                                "Scheduled Shift Transfer Applied",
                                tr_eff,
                                f"{tr_name} permanently moved from {tr_old_shift}-Shift to {tr_new_shift}-Shift (effective {tr_eff})"
                            )
                        )
                did_housekeeping_write = True

        app_df_c = pd.read_sql("SELECT * FROM Apparatus", conn_c)
        app_df_c.columns = [c.lower() for c in app_df_c.columns]
        app_df_c['oos_start_date'] = app_df_c['oos_start_date'].fillna('').astype(str).str.strip() if 'oos_start_date' in app_df_c.columns else ''
        app_df_c['oos_end_date'] = app_df_c['oos_end_date'].fillna('').astype(str).str.strip() if 'oos_end_date' in app_df_c.columns else ''

        exp_rigs = app_df_c[
            (app_df_c['status'] != 'In Service')
            & (app_df_c['oos_end_date'] != '')
            & (app_df_c['oos_end_date'] < station_today_str_key)
        ]
        if not exp_rigs.empty:
            with conn_c.cursor() as c_exp:
                for _, exp_r in exp_rigs.iterrows():
                    c_exp.execute(
                        "UPDATE Apparatus SET Status = 'In Service', OOS_Start_Date = '', OOS_End_Date = '' WHERE Rig_Name = %s",
                        (exp_r['rig_name'],)
                    )
            did_housekeeping_write = True

        with conn_c.cursor() as c_chk:
            if station_today_str_key >= MCNAMARA_THU_EFFECTIVE_DATE:
                c_chk.execute("SELECT COUNT(*) FROM System_Migrations WHERE Migration_Key = 'mcnamara_thu_24h_20270114'")
                if c_chk.fetchone()[0] == 0:
                    c_chk.execute(
                        "UPDATE Personnel SET Admin_24h_Day = 'Thursday' WHERE LOWER(Name) = 'mcnamara' AND (Admin_24h_Day IS NULL OR Admin_24h_Day IN ('', 'None', 'Tuesday'))"
                    )
                    c_chk.execute(
                        "INSERT INTO System_Migrations (Migration_Key, Applied_At) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        ('mcnamara_thu_24h_20270114', get_station_timestamp_str())
                    )
                    c_chk.execute(
                        "INSERT INTO Audit_Log (Timestamp_ET, Admin_Name, Action_Type, Target_Date, Details) VALUES (%s, %s, %s, %s, %s)",
                        (
                            get_station_timestamp_str(),
                            "System Auto-Schedule",
                            "Admin 24h Day Updated",
                            MCNAMARA_THU_EFFECTIVE_DATE,
                            "AC McNamara 24-hour Admin shift permanently updated from Tuesday to Thursday (effective 2027-01-14)"
                        )
                    )
                    did_housekeeping_write = True

            c_chk.execute("SELECT 1 FROM Position_Log WHERE Target_Date >= %s LIMIT 1", (station_today_str_key,))
            if c_chk.fetchone() is not None:
                c_chk.execute("DELETE FROM Position_Log WHERE Target_Date >= %s", (station_today_str_key,))
                did_housekeeping_write = True

        if did_housekeeping_write:
            conn_c._conn.commit()
            shift_tr_df = pd.read_sql("SELECT * FROM Shift_Transfers ORDER BY Effective_Date ASC, id ASC", conn_c)
            shift_tr_df.columns = [c.lower() for c in shift_tr_df.columns] if not shift_tr_df.empty else ["id", "name", "old_shift", "new_shift", "old_schedule", "new_schedule", "effective_date", "applied", "notes", "created_by", "created_at"]
            app_df_c = pd.read_sql("SELECT * FROM Apparatus", conn_c)
            app_df_c.columns = [c.lower() for c in app_df_c.columns]
            app_df_c['oos_start_date'] = app_df_c['oos_start_date'].fillna('').astype(str).str.strip() if 'oos_start_date' in app_df_c.columns else ''
            app_df_c['oos_end_date'] = app_df_c['oos_end_date'].fillna('').astype(str).str.strip() if 'oos_end_date' in app_df_c.columns else ''

        p_df = pd.read_sql("SELECT * FROM Personnel", conn_c)
        p_df.columns = [c.lower() for c in p_df.columns]
        p_df['hire_date'] = p_df['hire_date'].fillna('2020-01-01') if 'hire_date' in p_df.columns else '2020-01-01'
        p_df['tie_breaker'] = pd.to_numeric(p_df['tie_breaker'], errors='coerce').fillna(9999).astype(int) if 'tie_breaker' in p_df.columns else 9999
        p_df['admin_24h_day'] = p_df['admin_24h_day'].fillna('None') if 'admin_24h_day' in p_df.columns else 'None'
        p_df['staffs_trucks'] = p_df['staffs_trucks'].fillna(True).astype(bool) if 'staffs_trucks' in p_df.columns else True
        p_df['seat_restriction'] = p_df['seat_restriction'].fillna('None').replace('', 'None') if 'seat_restriction' in p_df.columns else 'None'
        p_df['restriction_note'] = p_df['restriction_note'].fillna('') if 'restriction_note' in p_df.columns else ''
        p_df['start_date'] = p_df['start_date'].fillna('').astype(str).str.strip() if 'start_date' in p_df.columns else ''

        lv_df = pd.read_sql("SELECT * FROM Leave_Ledger", conn_c)
        lv_df.columns = [c.lower() for c in lv_df.columns] if not lv_df.empty else ["id", "target_date", "name", "leave_type", "start_time", "end_time", "total_hours"]

        ot_df_all = pd.read_sql("SELECT * FROM Overtime_Log", conn_c)
        ot_df_all.columns = [c.lower() for c in ot_df_all.columns] if not ot_df_all.empty else ["id", "target_date", "name", "ot_type", "start_time", "end_time", "total_hours"]

        tr_df_all = pd.read_sql("SELECT * FROM Shift_Trades_V3", conn_c)
        tr_df_all.columns = [c.lower() for c in tr_df_all.columns] if not tr_df_all.empty else ["id", "date_1", "name_1", "date_2", "name_2", "start_time", "end_time", "total_hours"]

        aro_df_all = pd.read_sql("SELECT * FROM ARO_Watch", conn_c)
        aro_df_all.columns = [c.lower() for c in aro_df_all.columns] if not aro_df_all.empty else ["id", "target_date", "watch_period", "name"]

        ov_df_all = pd.read_sql("SELECT * FROM Manual_Overrides", conn_c)
        ov_df_all.columns = [c.lower() for c in ov_df_all.columns] if not ov_df_all.empty else ["id", "target_date", "name", "seat", "period"]
        ov_df_all['period'] = ov_df_all['period'].fillna('FULL') if 'period' in ov_df_all.columns else 'FULL'

        pos_df_all = pd.read_sql("SELECT Target_Date, Name, Position, Hours FROM Position_Log WHERE Target_Date < %s", conn_c, params=(station_today_str_key,))
        pos_df_all.columns = [c.lower() for c in pos_df_all.columns] if not pos_df_all.empty else ["target_date", "name", "position", "hours"]

        st_df = pd.read_sql("SELECT Name, Position, SUM(Hours) as Total_Hours FROM Position_Log WHERE Target_Date < %s GROUP BY Name, Position", conn_c, params=(station_today_str_key,))
        st_df.columns = [c.lower() for c in st_df.columns] if not st_df.empty else ["name", "position", "total_hours"]

        ev_df = pd.read_sql("SELECT * FROM Station_Events", conn_c)
        ev_df.columns = [c.lower() for c in ev_df.columns] if not ev_df.empty else ["id", "target_date", "event_type", "description", "start_time", "end_time", "instructor"]

        oos_log_df = pd.read_sql("SELECT * FROM Apparatus_OOS_Log ORDER BY Start_Date DESC, id DESC", conn_c)
        oos_log_df.columns = [c.lower() for c in oos_log_df.columns] if not oos_log_df.empty else ["id", "rig_name", "status", "start_date", "end_date", "notes", "created_by", "created_at"]

        rem_df = pd.read_sql("SELECT * FROM Recurring_Reminders ORDER BY id ASC", conn_c)
        rem_df.columns = [c.lower() for c in rem_df.columns] if not rem_df.empty else ["id", "title", "rule_type", "day_val", "weekday_val", "display_section", "assigned_to", "active", "created_by"]

        return {
            "personnel": p_df,
            "leave": lv_df,
            "ot": ot_df_all,
            "trades": tr_df_all,
            "aro_watch": aro_df_all,
            "overrides": ov_df_all,
            "pos_log": pos_df_all,
            "stats": st_df,
            "events": ev_df,
            "app_oos_log": oos_log_df,
            "apparatus": app_df_c,
            "reminders": rem_df,
            "shift_transfers": shift_tr_df,
        }
    finally:
        conn_c.close()


@st.cache_data(ttl=30, show_spinner=False)
def load_date_notes_and_details_cached(date_key):
    conn_c = get_db_connection()
    try:
        dn_df = pd.read_sql("SELECT * FROM Daily_Notes WHERE Target_Date = %s", conn_c, params=(date_key,))
        dn_df.columns = [c.lower() for c in dn_df.columns] if not dn_df.empty else ["target_date", "notes_text", "updated_by", "updated_at"]

        ex_df = pd.read_sql("SELECT * FROM Extra_Station_Details WHERE Target_Date = %s ORDER BY id ASC", conn_c, params=(date_key,))
        ex_df.columns = [c.lower() for c in ex_df.columns] if not ex_df.empty else ["id", "target_date", "task", "assigned_to", "created_by"]
        return dn_df, ex_df
    finally:
        conn_c.close()


@st.cache_data(ttl=30, show_spinner=False)
def load_ot_buckets_and_archives_cached():
    conn_c = get_db_connection()
    try:
        b_df = pd.read_sql("SELECT * FROM Overtime_Buckets", conn_c)
        a_df = pd.read_sql("SELECT * FROM OT_Archive ORDER BY id DESC", conn_c)
        return b_df, a_df
    finally:
        conn_c.close()


@st.cache_data(ttl=30, show_spinner=False)
def load_audit_log_cached():
    conn_c = get_db_connection()
    try:
        aud_df = pd.read_sql("SELECT id, Timestamp_ET, Admin_Name, Action_Type, Target_Date, Details FROM Audit_Log ORDER BY id DESC", conn_c)
        return aud_df
    finally:
        conn_c.close()


# Read Data & Authenticate Admin Session (Served from 30s TTL Cache; auto-invalidated on any DB write)
admin_users_df = load_admin_users_cached().copy()

# --- SIDEBAR: INDIVIDUAL ADMIN AUTH, SESSION LOCKOUT & NAVIGATION ---
st.sidebar.markdown("### 🔒 System Access")

if "auth_admin_name" not in st.session_state:
    st.session_state.auth_admin_name = None
    st.session_state.auth_admin_role = "Viewer"
    st.session_state.auth_source = None
if "pin_fail_count" not in st.session_state:
    st.session_state.pin_fail_count = 0
    st.session_state.pin_lockout_until = 0.0

# Re-verify active status if logged in via DB Admin_Users
if st.session_state.auth_admin_name and st.session_state.auth_source == "db":
    still_active = (
        admin_users_df[
            (admin_users_df['admin_name'] == st.session_state.auth_admin_name)
            & (admin_users_df['active'] == True)
        ]
        if not admin_users_df.empty else pd.DataFrame()
    )
    if still_active.empty:
        st.session_state.auth_admin_name = None
        st.session_state.auth_admin_role = "Viewer"
        st.session_state.auth_source = None
    else:
        st.session_state.auth_admin_role = str(still_active.iloc[0].get('role', 'Shift Officer') or 'Shift Officer')

now_epoch = time.time()
lockout_remaining = int(round(st.session_state.pin_lockout_until - now_epoch))

if st.session_state.auth_admin_name:
    current_admin_name = st.session_state.auth_admin_name
    current_admin_role = st.session_state.auth_admin_role
    is_full_admin = (current_admin_role == "Full Admin")
    is_admin = current_admin_role in ("Full Admin", "Shift Officer")
    can_edit_roster = current_admin_role in ("Full Admin", "Shift Officer", "Roster Editor")
    st.sidebar.success(f"✅ **{current_admin_name}**\n*({current_admin_role})*")
    if st.sidebar.button("🚪 Log Out", use_container_width=True, key="sidebar_logout_btn"):
        st.session_state.auth_admin_name = None
        st.session_state.auth_admin_role = "Viewer"
        st.session_state.auth_source = None
        st.rerun()
else:
    is_admin = False
    is_full_admin = False
    can_edit_roster = False
    current_admin_name = "Read-Only"
    current_admin_role = "Viewer"

    if lockout_remaining > 0:
        mins_rem = max(1, (lockout_remaining + 59) // 60)
        st.sidebar.error(f"⏳ Too many failed attempts. Locked for ~{mins_rem} min ({lockout_remaining}s).")
    else:
        with st.sidebar.form("sidebar_pin_login_form", clear_on_submit=True):
            entered_pin = st.text_input("Enter Individual PIN / Password", type="password")
            login_submitted = st.form_submit_button("🔓 Unlock Access", use_container_width=True)

        if login_submitted:
            clean_pin = entered_pin.strip()
            if clean_pin:
                matched_name = None
                matched_role = "Viewer"
                matched_source = None

                active_admins = admin_users_df[admin_users_df['active'] == True] if not admin_users_df.empty else pd.DataFrame()
                if not active_admins.empty:
                    for _, adm_r in active_admins.iterrows():
                        stored_p = str(adm_r['pin_code']).strip()
                        if verify_pin(clean_pin, stored_p):
                            matched_name = str(adm_r['admin_name'])
                            matched_role = str(adm_r.get('role', 'Shift Officer') or 'Shift Officer')
                            matched_source = "db"
                            if not is_hashed_pin(stored_p):
                                conn_up = get_db_connection()
                                try:
                                    with conn_up.cursor() as c_up:
                                        c_up.execute(
                                            "UPDATE Admin_Users SET Pin_Code = %s WHERE Admin_Name = %s",
                                            (hash_pin(clean_pin), matched_name)
                                        )
                                    conn_up.commit()
                                finally:
                                    conn_up.close()
                            break

                if not matched_name and isinstance(st.secrets.get("ADMIN_PINS"), dict):
                    for k_name, v_pin in st.secrets["ADMIN_PINS"].items():
                        if verify_pin(clean_pin, str(v_pin)):
                            matched_name = str(k_name)
                            matched_role = "Full Admin"
                            matched_source = "secrets"
                            break

                if not matched_name and ADMIN_PIN and verify_pin(clean_pin, ADMIN_PIN):
                    matched_name = "Master Admin"
                    matched_role = "Full Admin"
                    matched_source = "secrets"

                if matched_name:
                    st.session_state.auth_admin_name = matched_name
                    st.session_state.auth_admin_role = matched_role
                    st.session_state.auth_source = matched_source
                    st.session_state.pin_fail_count = 0
                    st.session_state.pin_lockout_until = 0.0
                    st.rerun()
                else:
                    st.session_state.pin_fail_count += 1
                    if st.session_state.pin_fail_count >= MAX_PIN_ATTEMPTS:
                        st.session_state.pin_lockout_until = time.time() + PIN_LOCKOUT_SECONDS
                        st.session_state.pin_fail_count = 0
                        st.sidebar.error("🚫 Maximum failed PIN attempts reached. Locked for 5 minutes.")
                    else:
                        rem_tries = MAX_PIN_ATTEMPTS - st.session_state.pin_fail_count
                        st.sidebar.error(f"❌ Invalid or Inactive PIN ({rem_tries} attempt{'s' if rem_tries != 1 else ''} left)")

        st.sidebar.info("👀 Read-Only Mode")

st.sidebar.divider()

st.sidebar.markdown("<div style='font-size: 1.25rem; font-weight: 600; margin-bottom: 5px;'>Select Target Date</div>", unsafe_allow_html=True)
target_date = st.sidebar.date_input("Select Target Date", get_station_today(), label_visibility="collapsed")
target_date_str = target_date.strftime("%Y-%m-%d")

anchor_date = datetime.date(2026, 9, 16)
shift_mod = (target_date - anchor_date).days % 3

if shift_mod == 0:
    selected_shift, top_shift_color = "A-Shift", "#F44336"
elif shift_mod == 1:
    selected_shift, top_shift_color = "B-Shift", "#2196F3"
else:
    selected_shift, top_shift_color = "C-Shift", "#4CAF50"

st.sidebar.divider()

st.sidebar.header("Navigation")
nav_options = [
    "📋 Daily Roster",
    "⏱️ Overtime Roster",
    "📅 Leave Calendar",
    "📆 Training & Events",
    "📊 Seat Statistics"
]
if is_admin:
    nav_options.extend(["✍️ Data Entry", "🛡️ Audit & Admin PINs"])

selected_page = st.sidebar.radio("Go to:", nav_options, label_visibility="collapsed")

station_today = get_station_today()
station_today_str = station_today.strftime("%Y-%m-%d")

_core_bundle = load_core_station_data_cached(station_today_str)
all_personnel_df = _core_bundle["personnel"].copy()
all_leave_df = _core_bundle["leave"].copy()
all_ot_df = _core_bundle["ot"].copy()
all_trades_df = _core_bundle["trades"].copy()
all_aro_watch_df = _core_bundle["aro_watch"].copy()
all_overrides_df = _core_bundle["overrides"].copy()
all_pos_log_df = _core_bundle["pos_log"].copy()
stats_df = _core_bundle["stats"].copy()
events_df = _core_bundle["events"].copy()
app_oos_log_df = _core_bundle["app_oos_log"].copy()
app_df = _core_bundle["apparatus"].copy()
recurring_reminders_df = _core_bundle["reminders"].copy()
shift_transfers_df = _core_bundle["shift_transfers"].copy()

aro_watch_df = all_aro_watch_df[all_aro_watch_df['target_date'] == target_date_str].copy() if not all_aro_watch_df.empty else pd.DataFrame(columns=["id", "target_date", "watch_period", "name"])
overrides_df = all_overrides_df[all_overrides_df['target_date'] == target_date_str].copy() if not all_overrides_df.empty else pd.DataFrame(columns=["id", "target_date", "name", "seat", "period"])

_dn_df_cached, _ex_df_cached = load_date_notes_and_details_cached(target_date_str)
daily_notes_df = _dn_df_cached.copy()
extra_details_df = _ex_df_cached.copy()


def log_audit_event(conn_or_cur, action_type, target_date_val, details_str, admin_override=None):
    """Records an admin action in Audit_Log with Eastern Time timestamp and the active admin's identity."""
    actor = admin_override if admin_override else current_admin_name
    ts_str = get_station_timestamp_str()
    td_str = str(target_date_val) if target_date_val else ""
    sql = "INSERT INTO Audit_Log (Timestamp_ET, Admin_Name, Action_Type, Target_Date, Details) VALUES (%s, %s, %s, %s, %s)"
    if hasattr(conn_or_cur, "cursor"):
        with conn_or_cur.cursor() as cur_log:
            cur_log.execute(sql, (ts_str, actor, action_type, td_str, details_str))
    else:
        conn_or_cur.execute(sql, (ts_str, actor, action_type, td_str, details_str))


def watch_overlaps_leave(watch_period_str, start_time, end_time, total_hours):
    """Returns True if an ARO watch period overlaps with a leave entry."""
    try:
        hrs_val = float(total_hours)
    except Exception:
        hrs_val = 24.0
    if hrs_val >= 24.0:
        return True
    try:
        l_s = time_to_shift_hr(start_time)
        l_e = time_to_shift_hr(end_time)
        if l_e <= l_s:
            l_e = min(24.0, l_s + hrs_val) if hrs_val > 0 else 24.0
        if "-" in str(watch_period_str):
            wp_s_str, wp_e_str = str(watch_period_str).split("-", 1)
            w_s = time_to_shift_hr(wp_s_str)
            w_e = time_to_shift_hr(wp_e_str)
            if w_e <= w_s:
                w_e = 24.0
            return max(l_s, w_s) < min(l_e, w_e)
    except Exception:
        pass
    return True


def override_overlaps_leave(ov_period, seat_rows, start_time, end_time, total_hours):
    """
    Returns True if a Manual_Overrides entry (`ov_period`) overlaps with a leave entry.
    - Full 24h leave always overlaps every lock on that date.
    - Partial leave unlocks FULL locks and any AM/PM/SEG lock whose working window overlaps the leave window,
      while preserving non-overlapping split coverage segments (e.g., working 1500-0400 before 0400-0700 leave).
    """
    try:
        hrs_val = float(total_hours)
    except Exception:
        hrs_val = 24.0
    if hrs_val >= 24.0:
        return True

    per = str(ov_period or "FULL").strip().upper()
    if per == "FULL":
        return True

    try:
        l_s = time_to_shift_hr(start_time)
        l_e = time_to_shift_hr(end_time)
        if l_e <= l_s:
            l_e = min(24.0, l_s + hrs_val) if hrs_val > 0 else 24.0
    except Exception:
        return True

    if per == "AM":
        return max(l_s, 0.0) < min(l_e, 8.0)
    if per == "PM":
        return max(l_s, 8.0) < min(l_e, 24.0)

    if per.startswith("SEG:"):
        parts = per.split(":")
        try:
            my_seq = int(parts[1])
        except Exception:
            my_seq = 1
        my_tok = parts[2] if len(parts) > 2 else ("0700" if my_seq == 1 else "AUTO")

        # Build ordered segment list for this seat so we know when this segment starts and ends
        seg_entries = []
        for _, _, _, r_per in seat_rows:
            rp = str(r_per or "").strip().upper()
            if rp.startswith("SEG:"):
                rp_parts = rp.split(":")
                try:
                    r_seq = int(rp_parts[1])
                except Exception:
                    r_seq = 1
                r_tok = rp_parts[2] if len(rp_parts) > 2 else ("0700" if r_seq == 1 else "AUTO")
                seg_entries.append((r_seq, r_tok))
        seg_entries.sort(key=lambda x: x[0])

        # Determine segment start hour
        if my_seq == 1:
            seg_s = 0.0
        elif my_tok != "AUTO":
            seg_s = time_to_shift_hr(my_tok)
        else:
            seg_s = 8.0 if my_seq == 2 else 16.0

        # Determine segment end hour from the next segment on the same seat
        next_segs = [se for se in seg_entries if se[0] > my_seq]
        if next_segs:
            nxt_tok = next_segs[0][1]
            if nxt_tok != "AUTO":
                seg_e = time_to_shift_hr(nxt_tok)
            else:
                # If the next segment is Auto and starts when this person's leave begins, assume handoff at l_s
                seg_e = l_s if l_s > seg_s else 24.0
        else:
            seg_e = 24.0

        if seg_e <= seg_s:
            return False
        return max(l_s, seg_s) < min(l_e, seg_e)

    return True


def unlock_seats_for_leave(cur, date_str_val, person_name, start_time="0700", end_time="0700", total_hours=24.0):
    """
    Automatically unlocks any overlapping Manual_Overrides seat locks (defaulting them back to Auto)
    and clears any overlapping ARO_Watch assignments for `person_name` on `date_str_val`
    when leave is logged or updated. Returns (unlocked_seats_list, cleared_watches_list).
    """
    clean_p = clean_display_name(person_name)
    if not clean_p or clean_p == "VACANT":
        return [], []

    unlocked_seats = []
    cur.execute(
        "SELECT id, Name, Seat, Period FROM Manual_Overrides WHERE Target_Date = %s",
        (date_str_val,)
    )
    all_day_ovs = cur.fetchall()
    ovs_by_seat = {}
    for row in all_day_ovs:
        ovs_by_seat.setdefault(str(row[2]), []).append(row)

    for ov_id, ov_name, ov_seat, ov_per in all_day_ovs:
        if clean_display_name(ov_name) == clean_p:
            seat_rows = ovs_by_seat.get(str(ov_seat), [])
            if override_overlaps_leave(ov_per, seat_rows, start_time, end_time, total_hours):
                cur.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ov_id,))
                seat_lbl = "Admin Crew Addition" if str(ov_seat).startswith("ADMIN_CREW") else str(ov_seat)
                unlocked_seats.append(seat_lbl)

    cleared_watches = []
    cur.execute(
        "SELECT id, Watch_Period, Name FROM ARO_Watch WHERE Target_Date = %s",
        (date_str_val,)
    )
    for w_id, w_period, w_name in cur.fetchall():
        if clean_display_name(w_name) == clean_p and watch_overlaps_leave(w_period, start_time, end_time, total_hours):
            cur.execute("DELETE FROM ARO_Watch WHERE id = %s", (w_id,))
            cleared_watches.append(str(w_period))

    if unlocked_seats or cleared_watches:
        parts = []
        if unlocked_seats:
            parts.append(f"Unlocked seat(s): {', '.join(unlocked_seats)}")
        if cleared_watches:
            parts.append(f"Cleared ARO watch(es): {', '.join(cleared_watches)}")
        log_audit_event(
            cur,
            "Auto-Unlocked on Leave",
            date_str_val,
            f"Leave entered for {clean_p} — " + " | ".join(parts)
        )

    return unlocked_seats, cleared_watches


def mark_past_dates_for_resync(cur, date_strs_iterable):
    """
    Clears `Position_Log` rows from the earliest modified historical date (`< station_today_str`)
    through yesterday so the Automatic Past-Shift Commit Engine immediately recomputes
    `Position_Log` and `Seat Statistics` chronologically on rerun—even when edits are made
    from the Leave Calendar, Overtime Roster, or Data Entry tabs.
    """
    past_dts = [str(d).strip() for d in date_strs_iterable if d and str(d).strip() < station_today_str]
    if past_dts:
        earliest_past = min(past_dts)
        cur.execute(
            "DELETE FROM Position_Log WHERE Target_Date >= %s AND Target_Date < %s",
            (earliest_past, station_today_str)
        )

# Evaluate Date-Aware Apparatus Status (Prevents today's OOS rigs from altering historical rosters or out-of-window forecasts)
default_rig_names = ["CH-222", "R-221", "E-221", "Tanker", "Crash-1", "Crash-3", "Crash-4", "Crash-8", "ARO"]
all_known_rigs = list(dict.fromkeys(default_rig_names + app_df['rig_name'].tolist()))
temp_rigs = [r for r in app_df['rig_name'].tolist() if r not in default_rig_names]


def get_app_status_for_date(check_date_str):
    """Returns `{rig_name: status_str}` specifically active on `check_date_str`."""
    d_str = str(check_date_str).strip()
    status_map = {r: "In Service" for r in all_known_rigs}

    matched_from_log = set()
    rigs_with_log_history = set()
    if not app_oos_log_df.empty:
        for _, row in app_oos_log_df.iterrows():
            r_nm = str(row.get('rig_name', '') or '').strip()
            if not r_nm:
                continue
            rigs_with_log_history.add(r_nm)
            if r_nm in matched_from_log:
                continue
            st_val = str(row.get('status', 'In Service') or 'In Service').strip()
            s_dt = str(row.get('start_date', '') or '').strip()
            e_dt = str(row.get('end_date', '') or '').strip()
            if s_dt and d_str < s_dt:
                continue
            if e_dt and d_str > e_dt:
                continue
            if st_val != "In Service":
                status_map[r_nm] = st_val
                matched_from_log.add(r_nm)

    # Fallback to Apparatus table only for rigs with no Apparatus_OOS_Log history (e.g., pre-v20 backup)
    for _, a_row in app_df.iterrows():
        r_nm = str(a_row['rig_name']).strip()
        if r_nm in matched_from_log or r_nm in rigs_with_log_history:
            continue
        a_stat = str(a_row.get('status', 'In Service') or 'In Service').strip()
        if a_stat == "In Service":
            continue
        s_dt = str(a_row.get('oos_start_date', '') or '').strip()
        e_dt = str(a_row.get('oos_end_date', '') or '').strip()
        eff_s = s_dt if s_dt else station_today_str
        if d_str >= eff_s and (not e_dt or d_str <= e_dt):
            status_map[r_nm] = a_stat

    return status_map


def get_oos_list_for_date(check_date_str):
    st_map = get_app_status_for_date(check_date_str)
    return [k for k, v in st_map.items() if v != "In Service"]


app_status_today_dict = get_app_status_for_date(station_today_str)
app_status_dict = get_app_status_for_date(target_date_str)
oos_list = [k for k, v in app_status_dict.items() if v != "In Service"]


def get_shift_slice_bounds(start_time, end_time, total_hours):
    """Converts (start_time, end_time, total_hours) on a 0700-0700 shift into (s_idx, e_idx) in [0..240]."""
    try:
        hrs_f = float(total_hours)
    except Exception:
        hrs_f = 24.0
    if hrs_f >= 24.0:
        return 0, 240
    s_idx = int(round(time_to_shift_hr(start_time) * 10))
    e_idx = int(round(time_to_shift_hr(end_time) * 10))
    if e_idx <= s_idx:
        if hrs_f > 0:
            e_idx = min(240, int(round((time_to_shift_hr(start_time) + hrs_f) * 10)))
        else:
            e_idx = 240
    s_idx = max(0, min(240, s_idx))
    e_idx = max(0, min(240, e_idx))
    return s_idx, e_idx


def find_overlapping_entries(cur, table_name, date_str_val, person_name, start_time, end_time, total_hours, exclude_id=None):
    """
    Checks `Leave_Ledger` or `Overtime_Log` for any existing entry for `person_name` on `date_str_val`
    whose working/absence time window overlaps `(start_time, end_time, total_hours)`.
    Returns a list of human-readable conflict descriptions.
    """
    type_col = "Leave_Type" if table_name == "Leave_Ledger" else "OT_Type"
    clean_target = clean_display_name(person_name).lower()
    if exclude_id is not None:
        cur.execute(
            f"SELECT id, Name, {type_col}, Start_Time, End_Time, Total_Hours FROM {table_name} WHERE Target_Date = %s AND id != %s",
            (date_str_val, int(exclude_id))
        )
    else:
        cur.execute(
            f"SELECT id, Name, {type_col}, Start_Time, End_Time, Total_Hours FROM {table_name} WHERE Target_Date = %s",
            (date_str_val,)
        )
    new_s, new_e = get_shift_slice_bounds(start_time, end_time, total_hours)
    conflicts = []
    for r_id, r_nm, r_tp, r_st, r_et, r_hrs in cur.fetchall():
        if clean_display_name(r_nm).lower() != clean_target:
            continue
        ex_s, ex_e = get_shift_slice_bounds(r_st, r_et, r_hrs)
        if max(new_s, ex_s) < min(new_e, ex_e):
            hrs_disp = int(float(r_hrs)) if float(r_hrs) % 1 == 0 else round(float(r_hrs), 1)
            conflicts.append(f"{r_tp} ({r_st}-{r_et}, {hrs_disp}h)")
    return conflicts


def compute_absence_state_for_date(leave_df_local, trades_df_local, date_str_local):
    """
    Computes exact 240-slice (6-minute resolution across 0700-0700) absence state per person
    for all leaves and traded-off windows on `date_str_local`.
    Prevents multiple partial leaves (e.g., 0700-1500 + 1700-2000) or 12h/16h partial leaves
    from falsely marking a working firefighter as full-day absent or hiding them from dropdowns.
    """
    leave_masks = {}
    trade_masks = {}
    partial_names = set()

    def _apply_mask(mask_dict, p_name, s_t, e_t, hrs_v):
        cn = clean_display_name(p_name)
        if not cn:
            return
        if cn not in mask_dict:
            mask_dict[cn] = [0] * 240
        s_i, e_i = get_shift_slice_bounds(s_t, e_t, hrs_v)
        for idx_sl in range(s_i, e_i):
            mask_dict[cn][idx_sl] = 1

    if leave_df_local is not None and not leave_df_local.empty:
        for _, l_row in leave_df_local.iterrows():
            hrs_f = float(l_row['total_hours'])
            _apply_mask(leave_masks, l_row['name'], l_row['start_time'], l_row['end_time'], hrs_f)
            if hrs_f < 24.0:
                partial_names.add(clean_display_name(l_row['name']))

    if trades_df_local is not None and not trades_df_local.empty:
        for _, t_row in trades_df_local.iterrows():
            hrs_f = float(t_row['total_hours'])
            if t_row['date_1'] == date_str_local:
                _apply_mask(trade_masks, t_row['name_1'], t_row['start_time'], t_row['end_time'], hrs_f)
                if hrs_f < 24.0:
                    partial_names.add(clean_display_name(t_row['name_1']))
            if t_row['date_2'] == date_str_local:
                _apply_mask(trade_masks, t_row['name_2'], t_row['start_time'], t_row['end_time'], hrs_f)
                if hrs_f < 24.0:
                    partial_names.add(clean_display_name(t_row['name_2']))

    all_abs_names = set(leave_masks.keys()).union(trade_masks.keys())
    abs_am = set()
    abs_pm = set()
    full_am_abs = set()
    full_pm_abs = set()
    full_day_abs = set()
    total_masks = {}

    for cn in all_abs_names:
        lm = leave_masks.get(cn)
        tm = trade_masks.get(cn)
        comb = [
            1 if ((lm[i] if lm else 0) or (tm[i] if tm else 0)) else 0
            for i in range(240)
        ]
        total_masks[cn] = comb
        am_hrs = sum(comb[0:80]) / 10.0
        pm_hrs = sum(comb[80:240]) / 10.0
        tot_hrs = am_hrs + pm_hrs

        is_full_24 = (tot_hrs >= 24.0)
        is_full_am = (am_hrs >= 8.0)
        is_full_pm = (pm_hrs >= 16.0)

        if is_full_24:
            full_day_abs.add(cn)
            full_am_abs.add(cn)
            full_pm_abs.add(cn)
            abs_am.add(cn)
            abs_pm.add(cn)
            continue

        if is_full_am:
            full_am_abs.add(cn)
            abs_am.add(cn)
            # Works at least some of PM since tot_hrs < 24.0
        elif is_full_pm:
            full_pm_abs.add(cn)
            abs_pm.add(cn)
            # Works at least some of AM since tot_hrs < 24.0
        elif am_hrs > 0.0 and pm_hrs == 0.0:
            abs_am.add(cn)
        elif pm_hrs > 0.0 and am_hrs == 0.0:
            if pm_hrs >= 6.0:
                abs_pm.add(cn)
        else:
            # Spans both AM & PM partially while working parts of both
            if am_hrs >= 4.0 and am_hrs >= pm_hrs:
                abs_am.add(cn)
            elif pm_hrs >= 8.0 and pm_hrs > am_hrs:
                abs_pm.add(cn)

    return {
        "abs_am": abs_am,
        "abs_pm": abs_pm,
        "full_am_abs": full_am_abs,
        "full_pm_abs": full_pm_abs,
        "full_day_abs": full_day_abs,
        "partial_names": list(partial_names),
        "total_masks": total_masks,
    }




personnel_info = {}
admin_names = set()
for _, r in all_personnel_df.iterrows():
    personnel_info[r['name']] = {
        'Seniority': r['seniority'],
        'Tie_Breaker': int(r.get('tie_breaker', 9999)),
        'Schedule': r['schedule'],
        'Core': r['core_manning'],
        'Shift': r['shift'],
        'Officer_1': bool(r.get('officer_1', False)),
        'Officer_2': bool(r.get('officer_2', False)),
        'Officer_3': bool(r.get('officer_3', False)),
        'Officer_4': bool(r.get('officer_4', False)),
        'Inspector': bool(r.get('inspector', False)),
        'Inspector_2': bool(r.get('inspector_2', False)),
        'Inspector_3': bool(r.get('inspector_3', False)),
        'Instructor': bool(r.get('instructor', False)),
        'Instructor_2': bool(r.get('instructor_2', False)),
        'Instructor_3': bool(r.get('instructor_3', False)),
        'EMR': bool(r.get('emr', False)),
        'EMT': bool(r.get('emt', False)),
        'Paramedic': bool(r.get('paramedic', False)),
        'Admin_24h_Day': r.get('admin_24h_day', 'None'),
        'Staffs_Trucks': bool(r.get('staffs_trucks', True)),
        'Seat_Restriction': str(r.get('seat_restriction', 'None') or 'None').strip(),
        'Restriction_Note': str(r.get('restriction_note', '') or '').strip(),
        'Start_Date': str(r.get('start_date', '') or '').strip()
    }
    if r['schedule'] == 'Admin':
        admin_names.add(r['name'])

transfers_by_person = {}
if not shift_transfers_df.empty:
    for _, tr_row in shift_transfers_df.iterrows():
        t_name = str(tr_row['name']).strip()
        if t_name not in transfers_by_person:
            transfers_by_person[t_name] = []
        transfers_by_person[t_name].append({
            'id': int(tr_row['id']),
            'old_shift': str(tr_row.get('old_shift', '') or '').strip(),
            'new_shift': str(tr_row['new_shift']).strip(),
            'old_schedule': str(tr_row.get('old_schedule', 'Structural') or 'Structural').strip(),
            'new_schedule': str(tr_row.get('new_schedule', 'Structural') or 'Structural').strip(),
            'effective_date': str(tr_row['effective_date']).strip(),
            'applied': bool(tr_row.get('applied', False)),
            'notes': str(tr_row.get('notes', '') or '').strip()
        })


def is_person_active_on_date(person_name, check_date_str):
    """
    Returns False if `person_name` has a future scheduling Start_Date after `check_date_str`.
    """
    c_name = clean_display_name(person_name)
    s_date = str(personnel_info.get(c_name, {}).get('Start_Date', '') or '').strip()
    if s_date and len(s_date) >= 10:
        return str(check_date_str) >= s_date[:10]
    return True


def get_effective_assignment_on_date(person_name, check_date_str):
    """
    Returns `(effective_shift, effective_schedule)` for `person_name` on `check_date_str`,
    accounting for both pending future transfers (`effective_date <= check_date_str`)
    and historical dates prior to already-applied transfers (`effective_date > check_date_str`).
    """
    c_name = clean_display_name(person_name)
    p_meta = personnel_info.get(c_name, {})
    eff_shift = str(p_meta.get('Shift', 'A') or 'A').strip()
    eff_sched = str(p_meta.get('Schedule', 'Structural') or 'Structural').strip()

    tr_list = transfers_by_person.get(c_name, [])
    if not tr_list:
        return eff_shift, eff_sched

    # 1. Step forward through any pending (not yet applied) transfers effective on or before check_date_str
    pending = [t for t in tr_list if not t['applied'] and t['effective_date'] <= check_date_str]
    for t in pending:
        eff_shift = t['new_shift']
        eff_sched = t['new_schedule']

    # 2. If check_date_str is earlier than any already-applied transfers, step backward to preserve historical shift
    applied_after = [t for t in tr_list if t['applied'] and t['effective_date'] > check_date_str]
    for t in reversed(applied_after):
        if t['old_shift']:
            eff_shift = t['old_shift']
        if t['old_schedule']:
            eff_sched = t['old_schedule']

    return eff_shift, eff_sched


def get_active_personnel_df_for_date(check_dt, shift_letter):
    """
    Returns a DataFrame of personnel active on `check_dt` whose effective shift on `check_dt`
    matches `shift_letter` (or 'ADMIN' on weekdays), with `shift` and `schedule` updated
    to their effective values on `check_dt`.
    """
    d_str = check_dt.strftime("%Y-%m-%d")
    is_weekday = check_dt.weekday() < 5
    rows = []
    for _, row in all_personnel_df.iterrows():
        p_name = row['name']
        if not is_person_active_on_date(p_name, d_str):
            continue
        eff_shift, eff_sched = get_effective_assignment_on_date(p_name, d_str)
        if eff_shift == shift_letter or (is_weekday and eff_shift == 'ADMIN'):
            r_copy = row.copy()
            r_copy['shift'] = eff_shift
            r_copy['schedule'] = eff_sched
            rows.append(r_copy)
    if not rows:
        return all_personnel_df.iloc[0:0].copy()
    return pd.DataFrame(rows)

def normalize_time_token(raw_t):
    """Normalizes user time input into 'AUTO' or a 4-digit HHMM string (e.g., '1500', '0400')."""
    val = str(raw_t or "").strip()
    if not val or val.upper() == "AUTO":
        return "AUTO"
    digits = "".join(ch for ch in val if ch.isdigit())
    if len(digits) == 3:
        digits = "0" + digits
    if len(digits) == 4:
        hh, mm = int(digits[:2]), int(digits[2:])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}{mm:02d}"
    return "AUTO"


def format_override_period_badge(per_raw):
    """Formats a Manual_Overrides.Period string into a clean human-readable badge."""
    per = str(per_raw or "FULL").strip().upper()
    if per == "FULL":
        return "Full Shift"
    if per == "AM":
        return "Start of Shift"
    if per == "PM":
        return "Relief Coverage"
    if per.startswith("SEG:"):
        parts = per.split(":")
        idx_s = parts[1] if len(parts) > 1 else "1"
        t_tok = parts[2] if len(parts) > 2 else "AUTO"
        if idx_s == "1":
            return "1st Coverage (0700)"
        t_disp = "Auto Time" if t_tok == "AUTO" else t_tok
        return f"Coverage #{idx_s} ({t_disp})"
    return per


def build_override_maps(ov_df_local, return_segments=False):
    """
    Parses Manual_Overrides rows into:
      - am_map: {seat: first_slot_person}
      - pm_map: {seat: last_slot_person}
      - seat_segments_map (when return_segments=True): {seat: [(seq_int, name_str, time_token), ...]}
    Supports 'FULL', legacy 'AM'/'PM', and multi-person 'SEG:<idx>:<time_or_auto>' entries.
    """
    am_map = {}
    pm_map = {}
    raw_seg_lists = {}
    legacy_am = {}
    legacy_pm = {}

    if ov_df_local is not None and not ov_df_local.empty:
        for _, ov_row in ov_df_local.iterrows():
            s = str(ov_row['seat'])
            n = str(ov_row['name'])
            per = str(ov_row.get('period') or 'FULL').strip().upper()
            if per.startswith("SEG:"):
                parts = per.split(":")
                try:
                    seq_num = int(parts[1])
                except Exception:
                    seq_num = 1
                t_tok = normalize_time_token(parts[2]) if len(parts) > 2 else ("0700" if seq_num == 1 else "AUTO")
                raw_seg_lists.setdefault(s, []).append((seq_num, n, t_tok))
            elif per == "FULL":
                am_map[s] = n
                pm_map[s] = n
                raw_seg_lists[s] = [(1, n, "0700")]
            elif per == "AM":
                am_map[s] = n
                legacy_am[s] = n
            elif per == "PM":
                pm_map[s] = n
                legacy_pm[s] = n

    # Convert any legacy AM/PM pairs into normalized segment lists
    for s in set(legacy_am.keys()).union(legacy_pm.keys()):
        if s in raw_seg_lists:
            continue
        a_n = legacy_am.get(s, "-- Auto --")
        p_n = legacy_pm.get(s, "-- Auto --")
        raw_seg_lists[s] = [(1, a_n, "0700"), (2, p_n, "AUTO")]

    seat_segments_map = {}
    for s, seg_items in raw_seg_lists.items():
        seg_items.sort(key=lambda x: x[0])
        seat_segments_map[s] = seg_items
        first_n = seg_items[0][1]
        last_n = seg_items[-1][1]
        if first_n and first_n != "-- Auto --":
            am_map[s] = first_n
        if last_n and last_n != "-- Auto --":
            pm_map[s] = last_n

    if return_segments:
        return am_map, pm_map, seat_segments_map
    return am_map, pm_map


seat_to_override_am, seat_to_override_pm, seat_to_override_segments = build_override_maps(overrides_df, return_segments=True)

stat_lookup = {}
if not stats_df.empty:
    for _, r in stats_df.iterrows():
        clean_name = r['name']
        if clean_name not in stat_lookup:
            stat_lookup[clean_name] = {}
        stat_lookup[clean_name][r['position']] = r['total_hours']

db_watches = dict(zip(aro_watch_df['watch_period'], aro_watch_df['name'])) if not aro_watch_df.empty else {}
db_shift = selected_shift[0]

personnel_df = get_active_personnel_df_for_date(target_date, db_shift)

leave_df = all_leave_df[all_leave_df['target_date'] == target_date_str] if not all_leave_df.empty else pd.DataFrame()
ot_df = all_ot_df[all_ot_df['target_date'] == target_date_str] if not all_ot_df.empty else pd.DataFrame()
all_names = sorted(all_personnel_df['name'].tolist())

officer_seats = [("CH-222", "AC"), ("E-221", "Station Captain"), ("R-221", "Crew Chief")]
rotating_seats = [
    ("ARO", "0700-1200 (Float)"),
    ("E-221", "Driver/Operator"),
    ("E-221", "Firefighter 1"),
    ("E-221", "Firefighter 2"),
    ("R-221", "Driver/Operator"),
    ("R-221", "Firefighter 1")
]
crash_seats = [("Crash-4", "Driver"), ("Crash-1", "Driver"), ("Crash-3", "Driver"), ("Crash-8", "Driver")]

all_seats_list = [
    "CH-222 | AC", "E-221 | Station Captain", "E-221 | Driver/Operator", "E-221 | Firefighter 1", "E-221 | Firefighter 2",
    "R-221 | Crew Chief", "R-221 | Driver/Operator", "R-221 | Firefighter 1", "ARO | 0700-1200 (Float)",
    "Crash-1 | Crew Chief", "Crash-1 | Driver", "Crash-1 | Firefighter",
    "Crash-3 | Crew Chief", "Crash-3 | Driver", "Crash-3 | Firefighter",
    "Crash-4 | Crew Chief", "Crash-4 | Driver", "Crash-4 | Firefighter",
    "Crash-8 | Crew Chief", "Crash-8 | Driver", "Crash-8 | Firefighter",
    "Tanker | Crew Chief", "Tanker | Driver"
]
for tr in temp_rigs:
    all_seats_list.append(f"{tr} | Crew Chief")
    all_seats_list.append(f"{tr} | Driver")
    all_seats_list.append(f"{tr} | Firefighter")

PRIMARY_RIGS = {"CH-222", "E-221", "R-221", "ARO"}
CROSS_STAFF_RIGS = {"Tanker", "Crash-1", "Crash-3", "Crash-4", "Crash-8"}


def is_cross_staff_seat(seat_str):
    if not seat_str or " | " not in str(seat_str):
        return False
    rig_part = str(seat_str).split(" | ")[0].strip()
    return rig_part in CROSS_STAFF_RIGS or rig_part in temp_rigs


def get_empty_rigs():
    rigs = {
        "CH-222": {"AC": ""},
        "R-221": {"Crew Chief": "", "Driver/Operator": "", "Firefighter 1": ""},
        "E-221": {"Station Captain": "", "Driver/Operator": "", "Firefighter 1": "", "Firefighter 2": ""},
        "ARO": {
            "0700-1200 (Float)": "",
            "1200-1700": "TBD (Draw)",
            "1700-2200": "TBD (Draw)",
            "2200-0600": "TBD (Draw)",
            "0600-0700": "TBD (Draw)"
        },
        "Crash-4": {"Crew Chief": "", "Driver": "", "Firefighter": ""},
        "Crash-1": {"Crew Chief": "", "Driver": "", "Firefighter": ""},
        "Crash-3": {"Crew Chief": "", "Driver": "", "Firefighter": ""},
        "Crash-8": {"Crew Chief": "", "Driver": "", "Firefighter": ""},
        "Tanker": {"Crew Chief": "", "Driver": ""}
    }
    for tr in temp_rigs:
        rigs[tr] = {"Crew Chief": "", "Driver": "", "Firefighter": ""}
    return rigs


def apply_cross_staffing_and_watches(rigs, d_watches, oos_list_local, locked_ov_local=None):
    def is_empty(val):
        return val in ["", "VACANT"]

    E_Capt = rigs.get("E-221", {}).get("Station Captain", "")
    E_Driver = rigs.get("E-221", {}).get("Driver/Operator", "")
    E_FF1 = rigs.get("E-221", {}).get("Firefighter 1", "")
    E_FF2 = rigs.get("E-221", {}).get("Firefighter 2", "")
    R_CC = rigs.get("R-221", {}).get("Crew Chief", "")
    R_Driver = rigs.get("R-221", {}).get("Driver/Operator", "")
    R_FF1 = rigs.get("R-221", {}).get("Firefighter 1", "")

    crash_priority = ["Crash-4", "Crash-8", "Crash-1", "Crash-3"]
    in_service_crashes = [c for c in crash_priority if c not in oos_list_local]

    # Collect anyone already manually locked onto an OOS Crash truck so they get reassigned
    displaced_crash_personnel = []
    for c_rig in crash_priority:
        if c_rig in oos_list_local:
            for pos in ["Crew Chief", "Driver", "Firefighter"]:
                val = rigs.get(c_rig, {}).get(pos, "")
                if not is_empty(val):
                    displaced_crash_personnel.append(val)
                if c_rig in rigs and pos in rigs[c_rig]:
                    rigs[c_rig][pos] = ""

    def already_on_any_crash(person_name):
        if is_empty(person_name):
            return True
        c_clean = clean_display_name(person_name)
        for c_rig in in_service_crashes:
            for pos in ["Crew Chief", "Driver", "Firefighter"]:
                existing = rigs.get(c_rig, {}).get(pos, "")
                if not is_empty(existing) and clean_display_name(existing) == c_clean:
                    return True
        return False

    # 1. Standard Primary Crash Truck Placements (for in-service Crash trucks, respecting Crash Driver eligibility)
    primary_crash_pairs = [
        ("Crash-4", E_Capt),
        ("Crash-8", E_FF2),
        ("Crash-1", E_Driver),
        ("Crash-3", E_FF1),
    ]
    for c_rig, p_name in primary_crash_pairs:
        if is_empty(p_name) or already_on_any_crash(p_name):
            continue
        if c_rig not in oos_list_local:
            can_drive_crash = is_seat_allowed(p_name, c_rig, "Driver")
            if can_drive_crash and is_empty(rigs[c_rig]["Driver"]):
                rigs[c_rig]["Driver"] = p_name
            elif is_empty(rigs[c_rig]["Crew Chief"]):
                rigs[c_rig]["Crew Chief"] = p_name
            elif not can_drive_crash and is_empty(rigs[c_rig].get("Firefighter", "")):
                rigs[c_rig]["Firefighter"] = p_name
            else:
                displaced_crash_personnel.append(p_name)
        else:
            displaced_crash_personnel.append(p_name)

    # 2. Rescue -> Tanker & OOS Rescue Cascade (respecting Tanker Driver eligibility)
    if "Tanker" not in oos_list_local:
        tanker_existing_clean = {
            clean_display_name(rigs["Tanker"]["Crew Chief"]),
            clean_display_name(rigs["Tanker"]["Driver"])
        }
        if is_empty(rigs["Tanker"]["Crew Chief"]):
            if not is_empty(R_CC) and clean_display_name(R_CC) not in tanker_existing_clean:
                rigs["Tanker"]["Crew Chief"] = R_CC
                tanker_existing_clean.add(clean_display_name(R_CC))
        if is_empty(rigs["Tanker"]["Driver"]):
            tanker_drv_cands = [
                cand for cand in [R_FF1, R_Driver]
                if not is_empty(cand) and clean_display_name(cand) not in tanker_existing_clean
            ]
            elig_tanker_drvs = [cand for cand in tanker_drv_cands if is_seat_allowed(cand, "Tanker", "Driver")]
            if elig_tanker_drvs:
                rigs["Tanker"]["Driver"] = elig_tanker_drvs[0]
                tanker_existing_clean.add(clean_display_name(elig_tanker_drvs[0]))

    if "R-221" in oos_list_local:
        for person in [R_CC, R_Driver, R_FF1]:
            if not is_empty(person) and not already_on_any_crash(person):
                displaced_crash_personnel.append(person)

    # 3. Reassign all displaced Crash / Rescue personnel across in-service Crash trucks:
    #    Pass 1: Fill up to 2 seats per truck (Driver & Crew Chief) in priority order (Crash-4, Crash-8, Crash-1, Crash-3)
    #    Pass 2: Fill a 3rd seat (Firefighter) per truck in priority order if necessary
    for person in displaced_crash_personnel:
        if is_empty(person) or already_on_any_crash(person):
            continue
        placed = False
        can_drive_crash = is_seat_allowed(person, "Crash", "Driver")
        # Pass 1: Fill up to 2 seats per in-service Crash truck
        for target_rig in in_service_crashes:
            if is_empty(rigs[target_rig]["Crew Chief"]):
                rigs[target_rig]["Crew Chief"] = person
                placed = True
                break
            elif can_drive_crash and is_empty(rigs[target_rig]["Driver"]):
                rigs[target_rig]["Driver"] = person
                placed = True
                break
        # Pass 2: Fill 3rd seat (Firefighter) if all in-service Crash trucks already have 2 personnel (or Driver is restricted)
        if not placed:
            for target_rig in in_service_crashes:
                if is_empty(rigs[target_rig].get("Firefighter", "")):
                    rigs[target_rig]["Firefighter"] = person
                    placed = True
                    break

    # 4. Enforce rank / seniority ordering on any in-service Crash truck manned by 2+ personnel:
    #    Highest-ranking individual (Officer role tier, then lowest Seniority #, then Tie Breaker) -> Crew Chief,
    #    next eligible Crash Driver -> Driver, 3rd person -> Firefighter.
    #    Explicit manual seat locks on that Crash truck are preserved untouched.
    locked_seats_set = set(locked_ov_local.keys()) if locked_ov_local else set()

    def _crash_rank_key(person_name):
        c_clean = clean_display_name(person_name)
        ac_name = rigs.get("CH-222", {}).get("AC", "")
        if not is_empty(ac_name) and clean_display_name(ac_name) == c_clean:
            role_tier = 0
        elif not is_empty(E_Capt) and clean_display_name(E_Capt) == c_clean:
            role_tier = 1
        elif not is_empty(R_CC) and clean_display_name(R_CC) == c_clean:
            role_tier = 2
        else:
            role_tier = 3
        p_meta = personnel_info.get(c_clean, {})
        sen = int(p_meta.get("Seniority", 999))
        tie = int(p_meta.get("Tie_Breaker", 9999))
        return (role_tier, sen, tie, c_clean)

    for target_rig in in_service_crashes:
        seat_order = ["Crew Chief", "Driver", "Firefighter"]
        occupied = [
            (pos, rigs[target_rig].get(pos, ""))
            for pos in seat_order
            if not is_empty(rigs[target_rig].get(pos, ""))
        ]
        if len(occupied) < 2:
            continue

        locked_pos_map = {}
        unlocked_people = []
        for pos, p_val in occupied:
            if f"{target_rig} | {pos}" in locked_seats_set:
                locked_pos_map[pos] = p_val
            else:
                unlocked_people.append(p_val)

        if not unlocked_people:
            continue

        unlocked_people.sort(key=_crash_rank_key)

        for pos in seat_order:
            if pos not in locked_pos_map and f"{target_rig} | {pos}" not in locked_seats_set:
                rigs[target_rig][pos] = ""

        remaining = list(unlocked_people)
        need_cc = ("Crew Chief" not in locked_pos_map) and (f"{target_rig} | Crew Chief" not in locked_seats_set)
        need_driver = ("Driver" not in locked_pos_map) and (f"{target_rig} | Driver" not in locked_seats_set)

        if need_cc and need_driver:
            elig_drivers = [p for p in remaining if is_seat_allowed(p, target_rig, "Driver")]
            if len(elig_drivers) == 0:
                rigs[target_rig]["Crew Chief"] = remaining.pop(0)
                if remaining:
                    rigs[target_rig]["Firefighter"] = remaining.pop(0)
                if remaining:
                    rigs[target_rig]["Driver"] = remaining.pop(0)
            elif len(elig_drivers) == 1 and elig_drivers[0] == remaining[0]:
                # Only the highest-ranking person is eligible to drive Crash trucks
                rigs[target_rig]["Driver"] = remaining.pop(0)
                if len(remaining) == 1:
                    rigs[target_rig]["Firefighter"] = remaining.pop(0)
                elif len(remaining) >= 2:
                    rigs[target_rig]["Crew Chief"] = remaining.pop(0)
                    rigs[target_rig]["Firefighter"] = remaining.pop(0)
            else:
                rigs[target_rig]["Crew Chief"] = remaining.pop(0)
                drv_pick = next((p for p in remaining if is_seat_allowed(p, target_rig, "Driver")), remaining[0])
                remaining.remove(drv_pick)
                rigs[target_rig]["Driver"] = drv_pick
                if remaining:
                    rigs[target_rig]["Firefighter"] = remaining.pop(0)
        else:
            if need_cc and remaining:
                rigs[target_rig]["Crew Chief"] = remaining.pop(0)
            if need_driver and remaining:
                drv_pick = next((p for p in remaining if is_seat_allowed(p, target_rig, "Driver")), remaining[0])
                remaining.remove(drv_pick)
                rigs[target_rig]["Driver"] = drv_pick
            if remaining and is_empty(rigs[target_rig].get("Firefighter", "")) and f"{target_rig} | Firefighter" not in locked_seats_set:
                rigs[target_rig]["Firefighter"] = remaining.pop(0)

    for wp in ["1200-1700", "1700-2200", "2200-0600", "0600-0700"]:
        if wp in d_watches:
            rigs["ARO"][wp] = d_watches[wp]

    return rigs


# --- PER-SEAT ELIGIBILITY & RESTRICTION HELPERS ---
def get_person_blocked_seats(name_str):
    c_name = clean_display_name(name_str)
    raw_val = personnel_info.get(c_name, {}).get('Seat_Restriction', 'None')
    return parse_blocked_seats(raw_val)


def is_seat_allowed(name_str, rig, pos):
    """Returns True if `name_str` is checked (eligible) for `(rig, pos)`."""
    blocked = get_person_blocked_seats(name_str)
    if not blocked:
        return True
    if str(rig).startswith("Crash") and pos == "Driver":
        return "Crash | Driver" not in blocked
    if rig == "Tanker" and pos == "Driver":
        return "Tanker | Driver" not in blocked
    return f"{rig} | {pos}" not in blocked


def can_fill_officer_seat(name_str, rig=None, pos=None):
    """Returns True if the member is eligible for the specific Officer seat `(rig, pos)`."""
    if rig and pos:
        return is_seat_allowed(name_str, rig, pos)
    blocked = get_person_blocked_seats(name_str)
    return not any(f"{r} | {p}" in blocked for r, p in officer_seats)


def is_rotating_seat_allowed(name_str, rig, pos):
    """Evaluates whether `name_str` is eligible to be auto-assigned to `(rig, pos)` among the rotating seats."""
    return is_seat_allowed(name_str, rig, pos)


def select_feasible_rotation_pool(cand_list, open_rot_seats):
    """
    Selects up to `len(open_rot_seats)` candidates from `cand_list` (preserving seniority order),
    swapping in a candidate from the remaining list if restricted seats in the initial pool
    would otherwise force a seat-eligibility violation when extra personnel (>9) are on duty.
    """
    n_needed = len(open_rot_seats)
    if len(cand_list) <= n_needed:
        pool = cand_list.copy()
        rem = []
        return pool, rem

    pool = cand_list[:n_needed]
    rem = cand_list[n_needed:]

    def count_blocked_in_open(name_s):
        return sum(1 for r, p in open_rot_seats if not is_rotating_seat_allowed(name_s, r, p))

    def has_zero_violation_assignment(sub_pool):
        for perm in itertools.permutations(sub_pool, len(open_rot_seats)):
            if all(is_rotating_seat_allowed(perm[i]["Name"], open_rot_seats[i][0], open_rot_seats[i][1]) for i in range(len(open_rot_seats))):
                return True
        return False

    if not has_zero_violation_assignment(pool) and rem:
        for r_idx, r_cand in enumerate(rem):
            r_blk = count_blocked_in_open(r_cand["Name"])
            for p_idx in range(len(pool) - 1, -1, -1):
                if count_blocked_in_open(pool[p_idx]["Name"]) > r_blk:
                    test_pool = pool.copy()
                    test_pool[p_idx] = r_cand
                    if has_zero_violation_assignment(test_pool):
                        swapped_out = pool[p_idx]
                        pool[p_idx] = r_cand
                        rem[r_idx] = swapped_out
                        break
            if has_zero_violation_assignment(pool):
                break

    return pool, rem


# --- OPTIMAL ROTATING SEAT BALANCER ---
def assign_optimal_rotating_seats(candidates_pool, open_seats_list, stats_local):
    """
    Globally assigns firefighters in `candidates_pool` to `open_seats_list` (up to 6 rotating seats)
    to strictly honor any Remedial / Seat Restrictions first, then minimize both individual seat hour
    deficits and apparatus-level (E-221 vs R-221 vs ARO) hour imbalance.
    """
    if not candidates_pool or not open_seats_list:
        return {}, candidates_pool

    n_assign = min(len(candidates_pool), len(open_seats_list))
    active_cands = candidates_pool[:n_assign]
    leftover_cands = candidates_pool[n_assign:]
    seats_to_fill = open_seats_list[:n_assign]

    all_rot_names = [f"{r} {p}" for r, p in rotating_seats]
    rig_seat_counts = {"ARO": 1.0, "E-221": 3.0, "R-221": 2.0}

    # Precompute each candidate's seat hours, personal average, and apparatus averages
    cand_profiles = {}
    for p in active_cands:
        c_name = clean_display_name(p["Name"])
        p_st = stats_local.get(c_name, {})
        s_hrs = {sn: float(p_st.get(sn, 0.0)) for sn in all_rot_names}
        avg_s = sum(s_hrs.values()) / 6.0
        rig_avgs = {}
        for r_key, r_cnt in rig_seat_counts.items():
            rig_avgs[r_key] = sum(s_hrs[f"{r_iter} {p_iter}"] for r_iter, p_iter in rotating_seats if r_iter == r_key) / r_cnt
        cand_profiles[p["Name"]] = {
            "clean": c_name,
            "is_admin": c_name in admin_names,
            "seat_hrs": s_hrs,
            "avg_seat": avg_s,
            "rig_avg": rig_avgs,
            "sen": p["Seniority"]
        }

    best_perm = None
    best_score = None

    for perm in itertools.permutations(active_cands, n_assign):
        restriction_violations = 0
        admin_in_aro = 0
        rel_seat_cost = 0.0
        raw_seat_cost = 0.0
        rig_balance_cost = 0.0
        tie_breaker = 0.0

        for idx, person in enumerate(perm):
            rig, pos = seats_to_fill[idx]
            seat_name = f"{rig} {pos}"
            prof = cand_profiles[person["Name"]]

            if not is_rotating_seat_allowed(prof["clean"], rig, pos):
                restriction_violations += 1

            if rig == "ARO" and prof["is_admin"]:
                admin_in_aro += 1

            h_s = prof["seat_hrs"].get(seat_name, 0.0)
            rel_s = h_s - prof["avg_seat"]
            rel_r = prof["rig_avg"].get(rig, 0.0) - prof["avg_seat"]

            rel_seat_cost += ((rel_s + 24.0) ** 2)
            raw_seat_cost += ((h_s + 24.0) ** 2)
            rig_balance_cost += ((rel_r + (24.0 / rig_seat_counts.get(rig, 1.0))) ** 2)
            tie_breaker += prof["sen"] * (idx + 1) * 0.0001

        # Combined cost prioritizes:
        # 0. Zero seat-restriction violations (Remedial / Grounded rules strictly enforced)
        # 1. Keeping Admin out of ARO Float if structural FF is available
        # 2. Equalizing seat hours (both relative to personal average and raw across shift) plus apparatus balance
        combined_metric = round(rel_seat_cost * 1.5 + raw_seat_cost * 1.0 + rig_balance_cost * 0.75, 4)
        score = (restriction_violations, admin_in_aro, combined_metric, round(rig_balance_cost, 4), round(tie_breaker, 6))
        if best_score is None or score < best_score:
            best_score = score
            best_perm = perm

    assigned_map = {}
    for idx, person in enumerate(best_perm):
        rig, pos = seats_to_fill[idx]
        assigned_map[(rig, pos)] = person["Name"]

    return assigned_map, leftover_cands


# --- CENTRALIZED ROSTER ASSIGNMENT ENGINE ---
def build_roster_assignment(am_c, pm_c, am_ov_local, pm_ov_local, stats_local, partial_leaves_list, seat_segs_local=None, oos_list_local=None):
    if oos_list_local is None:
        oos_list_local = oos_list
    am_r = get_empty_rigs()
    pm_r = get_empty_rigs()
    am_p = am_c.copy()
    am_all_lookup = {clean_display_name(p["Name"]): p["Name"] for p in am_c}

    # Identify any middle-segment relief personnel (e.g. Mefford in Lambert >> Mefford (1500) >> Bissett (0400))
    # and any seats whose PM slot was explicitly left '-- Auto --' so Slot 1 does not auto-carry over into PM.
    mid_seg_primary_clean = set()
    no_pm_carryover_seats = set()
    if seat_segs_local:
        for s_key, segs in seat_segs_local.items():
            if len(segs) >= 2 and segs[-1][1] == "-- Auto --":
                no_pm_carryover_seats.add(s_key)
            if len(segs) >= 3 and s_key in all_seats_list and not is_cross_staff_seat(s_key):
                for _, mid_n, _ in segs[1:-1]:
                    c_mid = clean_display_name(mid_n)
                    if c_mid and c_mid not in ("-- Auto --", "VACANT"):
                        mid_seg_primary_clean.add(c_mid)

    # 1a. AM Primary Overrides (CH-222, E-221, R-221, ARO) — consumes person from primary pool
    for seat_name, locked_name in am_ov_local.items():
        if seat_name not in all_seats_list or is_cross_staff_seat(seat_name):
            continue
        rig, pos = seat_name.split(" | ")
        if locked_name == "VACANT":
            am_r[rig][pos] = "VACANT"
        else:
            for i, p in enumerate(am_p):
                if clean_display_name(p["Name"]) == locked_name:
                    am_r[rig][pos] = am_p.pop(i)["Name"]
                    break

    # 1b. AM Cross-Staff / Secondary Overrides (Tanker, Crash Trucks, Temp Rigs)
    #     Locks the seat on the cross-staffed rig only if the member is actually on duty in AM (prevents on-leave members from appearing)
    for seat_name, locked_name in am_ov_local.items():
        if seat_name not in all_seats_list or not is_cross_staff_seat(seat_name):
            continue
        rig, pos = seat_name.split(" | ")
        if locked_name == "VACANT":
            am_r[rig][pos] = "VACANT"
        elif locked_name in am_all_lookup:
            am_r[rig][pos] = am_all_lookup[locked_name]

    # 2. AM Officers (honoring per-seat eligibility checkboxes)
    for rig, pos in officer_seats:
        if am_p and am_r[rig][pos] == "":
            chosen = None
            eligible_off_am = [p for p in am_p if can_fill_officer_seat(p["Name"], rig, pos)]
            if rig == "CH-222":
                cands = [p for p in eligible_off_am if p['Seniority'] <= 4]
                if cands:
                    chosen = cands[0]
            else:
                cert_cands = [p for p in eligible_off_am if personnel_info.get(clean_display_name(p["Name"]), {}).get('Officer_1', False)]
                if rig == "E-221":
                    pref_cands = [p for p in cert_cands if 6 <= p['Seniority'] <= 8]
                    if pref_cands:
                        chosen = pref_cands[0]
                    elif cert_cands:
                        chosen = cert_cands[0]
                elif rig == "R-221":
                    pref_cands = [p for p in cert_cands if p['Seniority'] == 5]
                    if not pref_cands:
                        pref_cands = [p for p in cert_cands if 9 <= p['Seniority'] <= 10]
                    if pref_cands:
                        chosen = pref_cands[0]
                    elif cert_cands:
                        chosen = cert_cands[0]

            if not chosen:
                am_p.sort(key=lambda x: (not can_fill_officer_seat(x["Name"], rig, pos), clean_display_name(x["Name"]) in partial_leaves_list, x["Seniority"]))
                if not am_p:
                    break
                chosen = am_p[0]

            am_r[rig][pos] = chosen["Name"]
            am_p.remove(chosen)

    # 3. AM Rotating (Global Minimum-Imbalance Assignment with Seat Restriction enforcement)
    open_am_rot = [(r, pos) for r, pos in rotating_seats if am_r[r][pos] == ""]
    rotation_pool, am_p = select_feasible_rotation_pool(am_p, open_am_rot)

    am_rot_assigned, leftover_am_rot = assign_optimal_rotating_seats(rotation_pool, open_am_rot, stats_local)
    for (rig, pos), chosen_name in am_rot_assigned.items():
        am_r[rig][pos] = chosen_name

    if leftover_am_rot:
        am_p = leftover_am_rot + am_p

    # Remove anyone from remaining am_p who was already manually locked onto a Crash seat (unless they already got a primary E-221/R-221/ARO seat)
    locked_crash_am_clean = {
        clean_display_name(am_r[r][p])
        for r in ["Crash-4", "Crash-8", "Crash-1", "Crash-3"]
        for p in ["Crew Chief", "Driver", "Firefighter"]
        if am_r.get(r, {}).get(p, "") not in ["", "VACANT"]
    }
    am_p = [p for p in am_p if clean_display_name(p["Name"]) not in locked_crash_am_clean]

    # 4. AM Crash (extra personnel above 9; assign eligible Crash Drivers first, then place non-drivers into Crew Chief/FF)
    for rig, pos in crash_seats:
        if rig not in oos_list_local and am_p and am_r[rig][pos] == "":
            elig_idx = next((i for i, p in enumerate(am_p) if is_seat_allowed(p["Name"], rig, pos)), None)
            if elig_idx is not None:
                am_r[rig][pos] = am_p.pop(elig_idx)["Name"]
    for rig, _ in crash_seats:
        if rig not in oos_list_local and am_p:
            if am_r[rig]["Crew Chief"] == "":
                am_r[rig]["Crew Chief"] = am_p.pop(0)["Name"]
            elif am_r[rig].get("Firefighter", "") == "":
                am_r[rig]["Firefighter"] = am_p.pop(0)["Name"]
    # If still extra personnel left over, place on any remaining crash_seats so OOS cascade can redistribute them
    for rig, pos in crash_seats:
        if am_p and am_r[rig][pos] == "":
            am_r[rig][pos] = am_p.pop(0)["Name"]

    # --- PM ASSIGNMENT ---
    pm_names = {p["Name"]: p for p in pm_c}
    pm_all_lookup = {clean_display_name(p["Name"]): p["Name"] for p in pm_c}
    assigned_pm_names = set()
    for pm_full_n in pm_names:
        if clean_display_name(pm_full_n) in mid_seg_primary_clean:
            assigned_pm_names.add(pm_full_n)

    # PM Primary Overrides
    for seat_name, locked_name in pm_ov_local.items():
        if seat_name not in all_seats_list or is_cross_staff_seat(seat_name):
            continue
        rig, pos = seat_name.split(" | ")
        if locked_name == "VACANT":
            pm_r[rig][pos] = "VACANT"
        else:
            for pm_name in pm_names:
                if clean_display_name(pm_name) == locked_name:
                    pm_r[rig][pos] = pm_name
                    assigned_pm_names.add(pm_name)
                    break

    # PM Cross-Staff Overrides (Tanker, Crash Trucks, Temp Rigs)
    #     Locks the seat on the cross-staffed rig only if the member is actually on duty in PM
    for seat_name, locked_name in pm_ov_local.items():
        if seat_name not in all_seats_list or not is_cross_staff_seat(seat_name):
            continue
        rig, pos = seat_name.split(" | ")
        if locked_name == "VACANT":
            pm_r[rig][pos] = "VACANT"
        elif locked_name in pm_all_lookup:
            pm_r[rig][pos] = pm_all_lookup[locked_name]

    # Carry over AM primary seats to PM where person continues working PM
    for rig, seats in am_r.items():
        if rig in CROSS_STAFF_RIGS or rig in temp_rigs:
            continue
        for pos, am_name in seats.items():
            if f"{rig} | {pos}" in no_pm_carryover_seats:
                continue
            if am_name not in ["", "VACANT"] and pm_r[rig][pos] == "":
                if am_name in pm_names and am_name not in assigned_pm_names:
                    pm_r[rig][pos] = am_name
                    assigned_pm_names.add(am_name)

    # Also carry over AM extra Crash Driver assignments if that person wasn't on a primary rig
    for rig, pos in crash_seats:
        am_name = am_r.get(rig, {}).get(pos, "")
        if am_name not in ["", "VACANT"] and pm_r[rig][pos] == "":
            if am_name in pm_names and am_name not in assigned_pm_names:
                pm_r[rig][pos] = am_name
                assigned_pm_names.add(am_name)

    structural_pm_pool = [pm_names[n] for n in pm_names if n not in assigned_pm_names]
    structural_pm_pool.sort(key=lambda x: x["Seniority"])

    for rig, pos in officer_seats:
        if pm_r[rig][pos] == "" and structural_pm_pool:
            chosen = None
            eligible_off_pm = [p for p in structural_pm_pool if can_fill_officer_seat(p["Name"], rig, pos)]
            if rig == "CH-222":
                cands = [p for p in eligible_off_pm if p['Seniority'] <= 4]
                if cands:
                    chosen = cands[0]
            else:
                cert_cands = [p for p in eligible_off_pm if personnel_info.get(clean_display_name(p["Name"]), {}).get('Officer_1', False)]
                if rig == "E-221":
                    pref_cands = [p for p in cert_cands if 6 <= p['Seniority'] <= 8]
                    if pref_cands:
                        chosen = pref_cands[0]
                    elif cert_cands:
                        chosen = cert_cands[0]
                elif rig == "R-221":
                    pref_cands = [p for p in cert_cands if p['Seniority'] == 5]
                    if not pref_cands:
                        pref_cands = [p for p in cert_cands if 9 <= p['Seniority'] <= 10]
                    if pref_cands:
                        chosen = pref_cands[0]
                    elif cert_cands:
                        chosen = cert_cands[0]

            if not chosen:
                structural_pm_pool.sort(key=lambda x: (not can_fill_officer_seat(x["Name"], rig, pos), clean_display_name(x["Name"]) in partial_leaves_list, x["Seniority"]))
                if not structural_pm_pool:
                    break
                chosen = structural_pm_pool[0]

            pm_r[rig][pos] = chosen["Name"]
            structural_pm_pool.remove(chosen)

    open_pm_rot = [(r, pos) for r, pos in rotating_seats if pm_r[r][pos] == ""]
    pm_rot_pool, structural_pm_pool = select_feasible_rotation_pool(structural_pm_pool, open_pm_rot)

    pm_rot_assigned, leftover_pm_rot = assign_optimal_rotating_seats(pm_rot_pool, open_pm_rot, stats_local)
    for (rig, pos), chosen_name in pm_rot_assigned.items():
        pm_r[rig][pos] = chosen_name

    if leftover_pm_rot:
        structural_pm_pool = leftover_pm_rot + structural_pm_pool

    locked_crash_pm_clean = {
        clean_display_name(pm_r[r][p])
        for r in ["Crash-4", "Crash-8", "Crash-1", "Crash-3"]
        for p in ["Crew Chief", "Driver", "Firefighter"]
        if pm_r.get(r, {}).get(p, "") not in ["", "VACANT"]
    }
    structural_pm_pool = [p for p in structural_pm_pool if clean_display_name(p["Name"]) not in locked_crash_pm_clean]

    for rig, pos in crash_seats:
        if rig not in oos_list_local and pm_r[rig][pos] == "" and structural_pm_pool:
            elig_idx = next((i for i, p in enumerate(structural_pm_pool) if is_seat_allowed(p["Name"], rig, pos)), None)
            if elig_idx is not None:
                pm_r[rig][pos] = structural_pm_pool.pop(elig_idx)["Name"]
    for rig, _ in crash_seats:
        if rig not in oos_list_local and structural_pm_pool:
            if pm_r[rig]["Crew Chief"] == "":
                pm_r[rig]["Crew Chief"] = structural_pm_pool.pop(0)["Name"]
            elif pm_r[rig].get("Firefighter", "") == "":
                pm_r[rig]["Firefighter"] = structural_pm_pool.pop(0)["Name"]
    for rig, pos in crash_seats:
        if pm_r[rig][pos] == "" and structural_pm_pool:
            pm_r[rig][pos] = structural_pm_pool.pop(0)["Name"]

    return am_r, pm_r


# --- PRESENCE CALCULATION (EXACT 240-SLICE MULTI-LEAVE AWARE) ---
abs_state_today = compute_absence_state_for_date(leave_df, all_trades_df, target_date_str)
leaves_am = set(abs_state_today["abs_am"])
leaves_pm = set(abs_state_today["abs_pm"])
full_am_absent_today = set(abs_state_today["full_am_abs"])
full_pm_absent_today = set(abs_state_today["full_pm_abs"])
full_day_absent_today = set(abs_state_today["full_day_abs"])
today_absence_masks = abs_state_today["total_masks"]
partial_leaves = list(abs_state_today["partial_names"])

trades_am_off, trades_pm_off = set(), set()
trades_am_work, trades_pm_work = {}, {}

if not all_trades_df.empty:
    for _, t in all_trades_df.iterrows():
        am_wrk, pm_wrk = parse_time(t['start_time'], t['end_time'], float(t['total_hours']), is_absence=False)
        if t['date_1'] == target_date_str:
            if am_wrk:
                trades_am_work[t['name_2']] = "Trade"
            if pm_wrk:
                trades_pm_work[t['name_2']] = "Trade"
        if t['date_2'] == target_date_str:
            if am_wrk:
                trades_am_work[t['name_1']] = "Trade"
            if pm_wrk:
                trades_pm_work[t['name_1']] = "Trade"

ot_am_work, ot_pm_work = {}, {}
if not ot_df.empty:
    for _, o in ot_df.iterrows():
        am, pm = parse_time(o['start_time'], o['end_time'], float(o['total_hours']), is_absence=False)
        suffix = "Guard" if "Guard" in str(o['ot_type']) else "OT"
        if am:
            ot_am_work[o['name']] = suffix
        if pm:
            ot_pm_work[o['name']] = suffix

all_working_am, all_working_pm = [], []
current_weekday = target_date.weekday()

for _, person in personnel_df.iterrows():
    name = person['name']
    admin_pm_active = is_admin_pm_active(person, current_weekday, target_date_str)

    if name not in leaves_am and name not in trades_am_off and name not in trades_am_work and name not in ot_am_work:
        all_working_am.append((name, ""))
    if admin_pm_active:
        if name not in leaves_pm and name not in trades_pm_off and name not in trades_pm_work and name not in ot_pm_work:
            all_working_pm.append((name, ""))

for name, suffix in trades_am_work.items():
    all_working_am.append((name, suffix))
for name, suffix in trades_pm_work.items():
    all_working_pm.append((name, suffix))
for name, suffix in ot_am_work.items():
    all_working_am.append((name, suffix))
for name, suffix in ot_pm_work.items():
    all_working_pm.append((name, suffix))

am_crew, admin_am = [], []
for name, suffix in all_working_am:
    p_meta = personnel_info.get(name, {})
    if not p_meta.get('Staffs_Trucks', True) and suffix not in ["Trade", "OT", "Guard"]:
        continue
    sen = p_meta.get('Seniority', 50)
    _, sched = get_effective_assignment_on_date(name, target_date_str)
    if suffix in ["Trade", "OT", "Guard"]:
        sched = 'Structural'
    d_name = f"{name} ({suffix})" if suffix else name
    if sched == 'Admin':
        admin_am.append({"Name": d_name, "Seniority": sen})
    else:
        am_crew.append({"Name": d_name, "Seniority": sen})

pm_crew, admin_pm = [], []
for name, suffix in all_working_pm:
    p_meta = personnel_info.get(name, {})
    if not p_meta.get('Staffs_Trucks', True) and suffix not in ["Trade", "OT", "Guard"]:
        continue
    sen = p_meta.get('Seniority', 50)
    _, sched = get_effective_assignment_on_date(name, target_date_str)
    if suffix in ["Trade", "OT", "Guard"]:
        sched = 'Structural'
    d_name = f"{name} ({suffix})" if suffix else name
    if sched == 'Admin':
        admin_pm.append({"Name": d_name, "Seniority": sen})
    else:
        pm_crew.append({"Name": d_name, "Seniority": sen})

admin_am.sort(key=lambda x: x["Seniority"], reverse=True)
admin_pm.sort(key=lambda x: x["Seniority"], reverse=True)

while len(am_crew) < 9 and len(admin_am) > 0:
    am_crew.append(admin_am.pop(0))
while len(pm_crew) < 9 and len(admin_pm) > 0:
    pm_crew.append(admin_pm.pop(0))

# Auto-unlock any stale seat locks for overlapping leave or ARO watches on target_date
full_day_leave_names_today = set(full_day_absent_today)
any_leave_names_today = set(today_absence_masks.keys())
if any_leave_names_today:
    stale_ov_ids_to_drop = set()
    if not overrides_df.empty and not leave_df.empty:
        ov_tuples_today = [
            (r['id'], r['name'], r['seat'], r.get('period') or 'FULL')
            for _, r in overrides_df.iterrows()
        ]
        ov_by_seat_today = {}
        for ot_row in ov_tuples_today:
            ov_by_seat_today.setdefault(str(ot_row[2]), []).append(ot_row)
        for ov_id, ov_name, ov_seat, ov_per in ov_tuples_today:
            c_ov_n = clean_display_name(ov_name)
            p_l_rows = leave_df[leave_df['name'].apply(clean_display_name) == c_ov_n]
            for _, l_row in p_l_rows.iterrows():
                if override_overlaps_leave(ov_per, ov_by_seat_today.get(str(ov_seat), []), l_row['start_time'], l_row['end_time'], l_row['total_hours']):
                    stale_ov_ids_to_drop.add(ov_id)
                    break

    stale_watch_present = False
    if not aro_watch_df.empty and not leave_df.empty:
        for _, w_row in aro_watch_df.iterrows():
            w_clean = clean_display_name(w_row['name'])
            p_l_rows = leave_df[leave_df['name'].apply(clean_display_name) == w_clean]
            for _, l_row in p_l_rows.iterrows():
                if watch_overlaps_leave(w_row['watch_period'], l_row['start_time'], l_row['end_time'], l_row['total_hours']):
                    stale_watch_present = True
                    break
            if stale_watch_present:
                break

    if stale_ov_ids_to_drop or stale_watch_present:
        conn_lc = get_db_connection()
        try:
            with conn_lc.cursor() as c_lc:
                for _, l_row in leave_df.iterrows():
                    unlock_seats_for_leave(
                        c_lc,
                        target_date_str,
                        l_row['name'],
                        l_row['start_time'],
                        l_row['end_time'],
                        l_row['total_hours']
                    )
            conn_lc.commit()
        finally:
            conn_lc.close()

        # Refresh in-memory overrides & watches so only truly conflicting locks are removed
        if not overrides_df.empty and stale_ov_ids_to_drop:
            overrides_df = overrides_df[~overrides_df['id'].isin(stale_ov_ids_to_drop)].copy()
        if not all_overrides_df.empty and stale_ov_ids_to_drop:
            all_overrides_df = all_overrides_df[~all_overrides_df['id'].isin(stale_ov_ids_to_drop)].copy()
        if not aro_watch_df.empty and not leave_df.empty:
            keep_watch_ids = []
            for _, w_row in aro_watch_df.iterrows():
                w_clean = clean_display_name(w_row['name'])
                p_l_rows = leave_df[leave_df['name'].apply(clean_display_name) == w_clean]
                if not any(watch_overlaps_leave(w_row['watch_period'], lr['start_time'], lr['end_time'], lr['total_hours']) for _, lr in p_l_rows.iterrows()):
                    keep_watch_ids.append(w_row['id'])
            aro_watch_df = aro_watch_df[aro_watch_df['id'].isin(keep_watch_ids)].copy()
            db_watches = dict(zip(aro_watch_df['watch_period'], aro_watch_df['name'])) if not aro_watch_df.empty else {}
        seat_to_override_am, seat_to_override_pm, seat_to_override_segments = build_override_maps(overrides_df, return_segments=True)

# Defensive filter: only drop locks if a member is completely absent for that entire block (0h worked)
# Partial/split-leave members (e.g., off 0700-1500 & 1700-2000, working 1500-1700 & 2000-0700) keep their valid working locks.
seat_to_override_am = {
    s: n for s, n in seat_to_override_am.items()
    if n == "VACANT" or clean_display_name(n) not in full_am_absent_today
}
seat_to_override_pm = {
    s: n for s, n in seat_to_override_pm.items()
    if n == "VACANT" or clean_display_name(n) not in full_pm_absent_today
}
filtered_segments_today = {}
for s_key, segs in seat_to_override_segments.items():
    kept = []
    for seq_i, seg_n, seg_t in segs:
        c_sn = clean_display_name(seg_n)
        if c_sn in ("-- Auto --", "VACANT") or c_sn not in full_day_absent_today:
            kept.append((seq_i, seg_n, seg_t))
    if kept:
        filtered_segments_today[s_key] = kept
seat_to_override_segments = filtered_segments_today

# Also include any Admin or partial-shift personnel manually locked into a seat (unless completely absent for that entire block)
forced_am_names = {
    clean_display_name(v) for v in seat_to_override_am.values()
    if v and v != "VACANT" and clean_display_name(v) not in full_am_absent_today
}
forced_pm_names = {
    clean_display_name(v) for v in seat_to_override_pm.values()
    if v and v != "VACANT" and clean_display_name(v) not in full_pm_absent_today
}

existing_am_clean = {clean_display_name(p["Name"]) for p in am_crew}
for f_name in forced_am_names:
    if f_name not in existing_am_clean and f_name in personnel_info:
        am_crew.append({"Name": f_name, "Seniority": personnel_info[f_name].get("Seniority", 50)})
        existing_am_clean.add(f_name)

existing_pm_clean = {clean_display_name(p["Name"]) for p in pm_crew}
for f_name in forced_pm_names:
    if f_name not in existing_pm_clean and f_name in personnel_info:
        pm_crew.append({"Name": f_name, "Seniority": personnel_info[f_name].get("Seniority", 50)})
        existing_pm_clean.add(f_name)

am_crew.sort(key=lambda x: x["Seniority"])
pm_crew.sort(key=lambda x: x["Seniority"])

# Anyone assigned to today's shift who works at least part of the 24h shift (not full-day absent) is always selectable in dropdowns
partial_working_shift_members = {
    clean_display_name(p_row['name'])
    for _, p_row in personnel_df.iterrows()
    if personnel_info.get(clean_display_name(p_row['name']), {}).get("Staffs_Trucks", True)
    and clean_display_name(p_row['name']) not in full_day_absent_today
    and not (
        str(p_row.get('shift', '')).upper() == 'ADMIN'
        and not is_admin_pm_active(p_row, current_weekday, target_date_str)
        and clean_display_name(p_row['name']) in full_am_absent_today
    )
}
truck_eligible_admins = {
    n for n, meta in personnel_info.items()
    if is_person_active_on_date(n, target_date_str)
    and get_effective_assignment_on_date(n, target_date_str)[1] == "Admin"
    and meta.get("Staffs_Trucks", True)
    and n not in full_day_absent_today
    and not (
        not is_admin_pm_active({"name": n, "shift": "ADMIN", "admin_24h_day": meta.get("Admin_24h_Day", "None")}, current_weekday, target_date_str)
        and n in full_am_absent_today
    )
}
all_on_duty = set([p["Name"] for p in am_crew] + [p["Name"] for p in pm_crew])
on_duty_dropdown_list = sorted(
    list(
        set([clean_display_name(n) for n in all_on_duty if n != "VACANT"])
        .union(partial_working_shift_members)
        .union(truck_eligible_admins)
    )
)

def _fmt_hhmm(raw_t):
    t = str(raw_t or "").replace(":", "").strip()
    if len(t) == 3:
        t = "0" + t
    return t


def get_transition_time_for_date(am_full, pm_full, date_str_local, ot_df_local, trades_df_local, leave_df_local, min_shift_hr=0.0):
    """
    Automatically detects the handoff time when `pm_full` relieves `am_full` on `date_str_local`,
    inspecting OT start/end times, partial Leave start/end times, and Shift Trade start/end times.
    When `min_shift_hr > 0` (e.g., 3rd coverage person relieving the 2nd coverage person), prioritizes
    transitions chronologically after `min_shift_hr`.
    """
    am_n = clean_display_name(am_full) if am_full else ""
    pm_n = clean_display_name(pm_full) if pm_full else ""

    candidates = []

    if pm_n and pm_n != "VACANT":
        if not ot_df_local.empty:
            for _, r in ot_df_local[ot_df_local['name'] == pm_n].iterrows():
                st_str = _fmt_hhmm(r['start_time'])
                if st_str and st_str != "0700":
                    candidates.append((1, st_str))
        if not trades_df_local.empty:
            cond = (
                ((trades_df_local['date_1'] == date_str_local) & (trades_df_local['name_2'] == pm_n)) |
                ((trades_df_local['date_2'] == date_str_local) & (trades_df_local['name_1'] == pm_n))
            )
            for _, r in trades_df_local[cond].iterrows():
                st_str = _fmt_hhmm(r['start_time'])
                if st_str and st_str != "0700":
                    candidates.append((1, st_str))
        if not leave_df_local.empty:
            for _, r in leave_df_local[leave_df_local['name'] == pm_n].iterrows():
                if float(r['total_hours']) < 24:
                    et_str = _fmt_hhmm(r['end_time'])
                    if et_str and et_str != "0700":
                        candidates.append((2, et_str))

    if am_n and am_n != "VACANT":
        if not leave_df_local.empty:
            for _, r in leave_df_local[leave_df_local['name'] == am_n].iterrows():
                st_str = _fmt_hhmm(r['start_time'])
                if st_str and st_str != "0700":
                    candidates.append((1, st_str))
        if not trades_df_local.empty:
            cond_off = (
                ((trades_df_local['date_1'] == date_str_local) & (trades_df_local['name_1'] == am_n)) |
                ((trades_df_local['date_2'] == date_str_local) & (trades_df_local['name_2'] == am_n))
            )
            for _, r in trades_df_local[cond_off].iterrows():
                st_str = _fmt_hhmm(r['start_time'])
                if st_str and st_str != "0700":
                    candidates.append((1, st_str))
            cond_wrk = (
                ((trades_df_local['date_1'] == date_str_local) & (trades_df_local['name_2'] == am_n)) |
                ((trades_df_local['date_2'] == date_str_local) & (trades_df_local['name_1'] == am_n))
            )
            for _, r in trades_df_local[cond_wrk].iterrows():
                et_str = _fmt_hhmm(r['end_time'])
                if et_str and et_str != "0700" and float(r['total_hours']) < 24:
                    candidates.append((1, et_str))
        if not ot_df_local.empty:
            for _, r in ot_df_local[ot_df_local['name'] == am_n].iterrows():
                et_str = _fmt_hhmm(r['end_time'])
                if et_str and et_str != "0700" and float(r['total_hours']) < 24:
                    candidates.append((1, et_str))

    if candidates:
        # Prefer candidates strictly after min_shift_hr; among those, highest priority then earliest shift time
        after_cands = [c for c in candidates if time_to_shift_hr(c[1]) > min_shift_hr + 0.01]
        chosen_pool = after_cands if after_cands else candidates
        chosen_pool.sort(key=lambda x: (x[0], time_to_shift_hr(x[1])))
        return chosen_pool[0][1]

    return "1500" if min_shift_hr < 8.0 else "2300"


def get_transition_time(am_full, pm_full, min_shift_hr=0.0):
    return get_transition_time_for_date(am_full, pm_full, target_date_str, ot_df, all_trades_df, leave_df, min_shift_hr=min_shift_hr)


def format_member_display_for_date(raw_name, date_str_local, ot_df_local, trades_df_local):
    """Ensures a member name includes their (OT), (Guard), or (Trade) badge if applicable on that date."""
    if not raw_name or raw_name == "VACANT":
        return "VACANT"
    if "(" in str(raw_name):
        return str(raw_name)
    c_name = clean_display_name(raw_name)
    if not ot_df_local.empty:
        m_ot = ot_df_local[ot_df_local['name'] == c_name]
        if not m_ot.empty:
            ot_t = str(m_ot.iloc[0].get('ot_type', ''))
            sfx = "Guard" if "Guard" in ot_t else "OT"
            return f"{c_name} ({sfx})"
    if not trades_df_local.empty:
        cond = (
            ((trades_df_local['date_1'] == date_str_local) & (trades_df_local['name_2'] == c_name)) |
            ((trades_df_local['date_2'] == date_str_local) & (trades_df_local['name_1'] == c_name))
        )
        if not trades_df_local[cond].empty:
            return f"{c_name} (Trade)"
    return c_name


def resolve_seat_chain_for_date(rig, pos, am_r_local, pm_r_local, segs_map_local, date_str_local, ot_df_local, trades_df_local, leave_df_local):
    """
    Returns an ordered list of `(display_name, start_time_hhmm)` tuples covering `(rig, pos)` across the 24h shift.
    Supports 1, 2, 3, or 4+ people (e.g., [('Lambert', '0700'), ('Mefford (OT)', '1500'), ('Bissett (OT)', '0400')]).
    """
    raw_am = am_r_local.get(rig, {}).get(pos, "")
    raw_pm = pm_r_local.get(rig, {}).get(pos, "")
    am_n = raw_am if raw_am else "VACANT"
    pm_n = raw_pm if raw_pm else "VACANT"

    if rig == "ARO" and pos != "0700-1200 (Float)":
        return [(am_n, "0700")]

    seat_key = f"{rig} | {pos}"
    raw_segs = segs_map_local.get(seat_key) if segs_map_local else None

    if raw_segs and len(raw_segs) >= 2:
        resolved_slots = []
        n_slots = len(raw_segs)
        for idx_s, (_, slot_name, t_tok) in enumerate(raw_segs):
            if slot_name == "-- Auto --":
                if idx_s == 0:
                    disp_n = am_n
                elif idx_s == n_slots - 1:
                    disp_n = pm_n
                else:
                    disp_n = pm_n if pm_n != "VACANT" else am_n
            else:
                disp_n = format_member_display_for_date(slot_name, date_str_local, ot_df_local, trades_df_local)
            if not disp_n:
                disp_n = "VACANT"
            resolved_slots.append((disp_n, t_tok))

        # Collapse consecutive duplicate names while keeping the earliest start time
        collapsed = []
        for disp_n, t_tok in resolved_slots:
            if collapsed and collapsed[-1][0] == disp_n:
                continue
            collapsed.append((disp_n, t_tok))

        chain = [(collapsed[0][0], "0700")]
        prev_shift_hr = 0.0
        for idx_c in range(1, len(collapsed)):
            curr_disp, t_tok = collapsed[idx_c]
            prev_disp = chain[-1][0]
            if t_tok and t_tok != "AUTO":
                sw_t = _fmt_hhmm(t_tok)
            else:
                sw_t = get_transition_time_for_date(
                    prev_disp, curr_disp, date_str_local,
                    ot_df_local, trades_df_local, leave_df_local,
                    min_shift_hr=prev_shift_hr
                )
            chain.append((curr_disp, sw_t))
            prev_shift_hr = time_to_shift_hr(sw_t)
        return chain

    # If this is a cross-staffed rig (Crash truck or Tanker) without its own explicit override,
    # inherit any 3+ person chain from the primary seat (E-221 / R-221) it cross-staffs!
    if segs_map_local and (rig in CROSS_STAFF_RIGS or rig in temp_rigs):
        for p_seat_key, p_segs in segs_map_local.items():
            if len(p_segs) >= 3 and " | " in p_seat_key and not is_cross_staff_seat(p_seat_key):
                p_rig, p_pos = p_seat_key.split(" | ", 1)
                p_am = am_r_local.get(p_rig, {}).get(p_pos, "") or "VACANT"
                p_pm = pm_r_local.get(p_rig, {}).get(p_pos, "") or "VACANT"
                if clean_display_name(p_am) == clean_display_name(am_n) and clean_display_name(p_pm) == clean_display_name(pm_n):
                    return resolve_seat_chain_for_date(
                        p_rig, p_pos, am_r_local, pm_r_local, segs_map_local,
                        date_str_local, ot_df_local, trades_df_local, leave_df_local
                    )

    if am_n == pm_n:
        return [(am_n, "0700")]

    sw_t = get_transition_time_for_date(am_n, pm_n, date_str_local, ot_df_local, trades_df_local, leave_df_local, min_shift_hr=0.0)
    return [(am_n, "0700"), (pm_n, sw_t)]


def format_seat_chain_text(chain, html_mode=False):
    """Formats [(p1, '0700'), (p2, '1500'), (p3, '0400')] into 'p1 >> p2 (1500) >> p3 (0400)'."""
    if not chain:
        return "VACANT"
    if len(chain) == 1:
        return chain[0][0]
    sep = " &raquo; " if html_mode else " >> "
    parts = [chain[0][0]]
    for p_name, t_str in chain[1:]:
        parts.append(f"{p_name} ({t_str})")
    return sep.join(parts)


def simulate_single_date_roster(sim_dt, running_stats):
    """
    Computes the full AM/PM roster and Position_Log records for `sim_dt` using `running_stats`,
    and increments `running_stats` with the resulting seat hours and watches.
    """
    sim_str = sim_dt.strftime("%Y-%m-%d")
    sim_mod = (sim_dt - anchor_date).days % 3
    sim_shift = "A" if sim_mod == 0 else ("B" if sim_mod == 1 else "C")

    l_df = all_leave_df[all_leave_df['target_date'] == sim_str] if not all_leave_df.empty else pd.DataFrame()
    o_df = all_ot_df[all_ot_df['target_date'] == sim_str] if not all_ot_df.empty else pd.DataFrame()
    t_df = all_trades_df[(all_trades_df['date_1'] == sim_str) | (all_trades_df['date_2'] == sim_str)] if not all_trades_df.empty else pd.DataFrame()
    ov_df = all_overrides_df[all_overrides_df['target_date'] == sim_str] if not all_overrides_df.empty else pd.DataFrame()
    w_df = all_aro_watch_df[all_aro_watch_df['target_date'] == sim_str] if not all_aro_watch_df.empty else pd.DataFrame()

    sim_ov_am, sim_ov_pm, sim_ov_segs = build_override_maps(ov_df, return_segments=True)
    sim_w_dict = dict(zip(w_df['watch_period'], w_df['name'])) if not w_df.empty else {}

    sim_pdf = get_active_personnel_df_for_date(sim_dt, sim_shift)

    s_abs_state = compute_absence_state_for_date(l_df, t_df, sim_str)
    s_l_am = set(s_abs_state["abs_am"])
    s_l_pm = set(s_abs_state["abs_pm"])
    s_full_am_abs = set(s_abs_state["full_am_abs"])
    s_full_pm_abs = set(s_abs_state["full_pm_abs"])
    s_full_day_abs = set(s_abs_state["full_day_abs"])
    s_p_leaves = list(s_abs_state["partial_names"])

    s_t_am_off, s_t_pm_off, s_t_am_w, s_t_pm_w = set(), set(), {}, {}
    if not t_df.empty:
        for _, t in t_df.iterrows():
            am_wrk, pm_wrk = parse_time(t['start_time'], t['end_time'], float(t['total_hours']), is_absence=False)
            if t['date_1'] == sim_str:
                if am_wrk:
                    s_t_am_w[t['name_2']] = "Trade"
                if pm_wrk:
                    s_t_pm_w[t['name_2']] = "Trade"
            if t['date_2'] == sim_str:
                if am_wrk:
                    s_t_am_w[t['name_1']] = "Trade"
                if pm_wrk:
                    s_t_pm_w[t['name_1']] = "Trade"

    s_o_am, s_o_pm = {}, {}
    if not o_df.empty:
        for _, o in o_df.iterrows():
            am, pm = parse_time(o['start_time'], o['end_time'], float(o['total_hours']), is_absence=False)
            suffix = "Guard" if "Guard" in str(o['ot_type']) else "OT"
            if am:
                s_o_am[o['name']] = suffix
            if pm:
                s_o_pm[o['name']] = suffix

    s_aw_am, s_aw_pm = [], []
    for _, person in sim_pdf.iterrows():
        name = person['name']
        admin_pm_active = is_admin_pm_active(person, sim_dt.weekday(), sim_str)
        if name not in s_l_am and name not in s_t_am_off and name not in s_t_am_w and name not in s_o_am:
            s_aw_am.append((name, ""))
        if admin_pm_active:
            if name not in s_l_pm and name not in s_t_pm_off and name not in s_t_pm_w and name not in s_o_pm:
                s_aw_pm.append((name, ""))

    for name, suffix in s_t_am_w.items():
        s_aw_am.append((name, suffix))
    for name, suffix in s_t_pm_w.items():
        s_aw_pm.append((name, suffix))
    for name, suffix in s_o_am.items():
        s_aw_am.append((name, suffix))
    for name, suffix in s_o_pm.items():
        s_aw_pm.append((name, suffix))

    s_am_c, s_admin_am = [], []
    for name, suffix in s_aw_am:
        p_meta = personnel_info.get(name, {})
        if not p_meta.get('Staffs_Trucks', True) and suffix not in ["Trade", "OT", "Guard"]:
            continue
        sen = p_meta.get('Seniority', 50)
        _, sched = get_effective_assignment_on_date(name, sim_str)
        if suffix in ["Trade", "OT", "Guard"]:
            sched = 'Structural'
        d_name = f"{name} ({suffix})" if suffix else name
        if sched == 'Admin':
            s_admin_am.append({"Name": d_name, "Seniority": sen})
        else:
            s_am_c.append({"Name": d_name, "Seniority": sen})

    s_pm_c, s_admin_pm = [], []
    for name, suffix in s_aw_pm:
        p_meta = personnel_info.get(name, {})
        if not p_meta.get('Staffs_Trucks', True) and suffix not in ["Trade", "OT", "Guard"]:
            continue
        sen = p_meta.get('Seniority', 50)
        _, sched = get_effective_assignment_on_date(name, sim_str)
        if suffix in ["Trade", "OT", "Guard"]:
            sched = 'Structural'
        d_name = f"{name} ({suffix})" if suffix else name
        if sched == 'Admin':
            s_admin_pm.append({"Name": d_name, "Seniority": sen})
        else:
            s_pm_c.append({"Name": d_name, "Seniority": sen})

    s_admin_am.sort(key=lambda x: x["Seniority"], reverse=True)
    s_admin_pm.sort(key=lambda x: x["Seniority"], reverse=True)

    while len(s_am_c) < 9 and len(s_admin_am) > 0:
        s_am_c.append(s_admin_am.pop(0))
    while len(s_pm_c) < 9 and len(s_admin_pm) > 0:
        s_pm_c.append(s_admin_pm.pop(0))

    sim_ov_am = {
        s: n for s, n in sim_ov_am.items()
        if n == "VACANT" or clean_display_name(n) not in s_full_am_abs
    }
    sim_ov_pm = {
        s: n for s, n in sim_ov_pm.items()
        if n == "VACANT" or clean_display_name(n) not in s_full_pm_abs
    }
    sim_ov_segs = {
        sk: [seg for seg in segs if clean_display_name(seg[1]) in ("-- Auto --", "VACANT") or clean_display_name(seg[1]) not in s_full_day_abs]
        for sk, segs in sim_ov_segs.items()
    }
    sim_ov_segs = {sk: segs for sk, segs in sim_ov_segs.items() if segs}
    if not l_df.empty and sim_w_dict:
        sim_w_dict = {
            wp: wn for wp, wn in sim_w_dict.items()
            if not any(
                watch_overlaps_leave(wp, lr['start_time'], lr['end_time'], lr['total_hours'])
                for _, lr in l_df[l_df['name'].apply(clean_display_name) == clean_display_name(wn)].iterrows()
            )
        }
    s_forced_am = {
        clean_display_name(v) for v in sim_ov_am.values()
        if v and v != "VACANT" and clean_display_name(v) not in s_full_am_abs
    }
    s_forced_pm = {
        clean_display_name(v) for v in sim_ov_pm.values()
        if v and v != "VACANT" and clean_display_name(v) not in s_full_pm_abs
    }

    s_ex_am_clean = {clean_display_name(p["Name"]) for p in s_am_c}
    for f_name in s_forced_am:
        if f_name not in s_ex_am_clean and f_name in personnel_info:
            s_am_c.append({"Name": f_name, "Seniority": personnel_info[f_name].get("Seniority", 50)})
            s_ex_am_clean.add(f_name)

    s_ex_pm_clean = {clean_display_name(p["Name"]) for p in s_pm_c}
    for f_name in s_forced_pm:
        if f_name not in s_ex_pm_clean and f_name in personnel_info:
            s_pm_c.append({"Name": f_name, "Seniority": personnel_info[f_name].get("Seniority", 50)})
            s_ex_pm_clean.add(f_name)

    s_am_c.sort(key=lambda x: x["Seniority"])
    s_pm_c.sort(key=lambda x: x["Seniority"])

    sim_oos_list = get_oos_list_for_date(sim_str)
    s_am_r_raw, s_pm_r_raw = build_roster_assignment(s_am_c, s_pm_c, sim_ov_am, sim_ov_pm, running_stats, s_p_leaves, sim_ov_segs, oos_list_local=sim_oos_list)
    s_am_r = apply_cross_staffing_and_watches(s_am_r_raw, sim_w_dict, sim_oos_list, locked_ov_local=sim_ov_am)
    s_pm_r = apply_cross_staffing_and_watches(s_pm_r_raw, sim_w_dict, sim_oos_list, locked_ov_local=sim_ov_pm)

    records = []
    for rig, seats in s_am_r.items():
        for pos, am_name in seats.items():
            pm_name = s_pm_r[rig][pos]
            seat_name = f"{rig} {pos}"
            if rig == "ARO" and pos != "0700-1200 (Float)":
                continue
            if rig in ["Crash-4", "Crash-1", "Crash-3", "Crash-8"] and pos in ["Crew Chief", "Firefighter"]:
                continue
            if rig == "Tanker":
                continue

            seg_chain = resolve_seat_chain_for_date(rig, pos, s_am_r, s_pm_r, sim_ov_segs, sim_str, o_df, t_df, l_df)
            for idx_seg, (seg_person, seg_start_str) in enumerate(seg_chain):
                s_hr_start = 0.0 if idx_seg == 0 else time_to_shift_hr(seg_start_str)
                s_hr_end = 24.0 if idx_seg == len(seg_chain) - 1 else time_to_shift_hr(seg_chain[idx_seg + 1][1])
                seg_hrs = round(max(0.0, s_hr_end - s_hr_start), 1)
                clean_seg_p = clean_display_name(seg_person)
                if clean_seg_p and clean_seg_p != "VACANT" and seg_hrs > 0:
                    records.append((sim_str, clean_seg_p, seat_name, seg_hrs))
                    if clean_seg_p not in running_stats:
                        running_stats[clean_seg_p] = {}
                    running_stats[clean_seg_p][seat_name] = running_stats[clean_seg_p].get(seat_name, 0.0) + seg_hrs

    am_float = s_am_r["ARO"]["0700-1200 (Float)"]
    if am_float and am_float != "VACANT":
        clean_am = clean_display_name(am_float)
        records.append((sim_str, clean_am, "Watch: 0700-1200", 1.0))
        if clean_am not in running_stats:
            running_stats[clean_am] = {}
        running_stats[clean_am]["Watch: 0700-1200"] = running_stats[clean_am].get("Watch: 0700-1200", 0.0) + 1.0

    for wp in ["1200-1700", "1700-2200", "2200-0600", "0600-0700"]:
        if wp in sim_w_dict and sim_w_dict[wp] not in ["", "--"]:
            clean_w = clean_display_name(sim_w_dict[wp])
            records.append((sim_str, clean_w, f"Watch: {wp}", 1.0))
            if clean_w not in running_stats:
                running_stats[clean_w] = {}
            running_stats[clean_w][f"Watch: {wp}"] = running_stats[clean_w].get(f"Watch: {wp}", 0.0) + 1.0

    return s_am_r, s_pm_r, records


# --- AUTOMATIC PAST-SHIFT COMMIT ENGINE (CHRONOLOGICAL CATCH-UP & HISTORICAL RE-SYNC) ---
logged_past_dates = set(all_pos_log_df['target_date'].unique().tolist()) if not all_pos_log_df.empty else set()
yesterday_dt = station_today - datetime.timedelta(days=1)

if logged_past_dates:
    try:
        min_logged_dt = datetime.datetime.strptime(min(logged_past_dates), "%Y-%m-%d").date()
    except Exception:
        min_logged_dt = yesterday_dt
    start_catchup_dt = min(min_logged_dt, yesterday_dt)
else:
    start_catchup_dt = yesterday_dt

missing_past_dates = []
cur_catchup = start_catchup_dt
while cur_catchup <= yesterday_dt:
    c_str = cur_catchup.strftime("%Y-%m-%d")
    if c_str not in logged_past_dates:
        missing_past_dates.append(cur_catchup)
    cur_catchup += datetime.timedelta(days=1)

if missing_past_dates:
    # Build base stat_lookup strictly prior to the first missing past date so chronological catch-up never double-counts
    first_missing_str = missing_past_dates[0].strftime("%Y-%m-%d")
    prior_pos_df = all_pos_log_df[all_pos_log_df['target_date'] < first_missing_str] if not all_pos_log_df.empty else pd.DataFrame()
    catchup_stat_lookup = {}
    if not prior_pos_df.empty:
        grp_prior = prior_pos_df.groupby(['name', 'position'])['hours'].sum().reset_index()
        for _, r_p in grp_prior.iterrows():
            cn_p = r_p['name']
            if cn_p not in catchup_stat_lookup:
                catchup_stat_lookup[cn_p] = {}
            catchup_stat_lookup[cn_p][r_p['position']] = float(r_p['hours'])

    auto_commit_records = []
    for m_dt in missing_past_dates:
        try:
            _, _, m_recs = simulate_single_date_roster(m_dt, catchup_stat_lookup)
            auto_commit_records.extend(m_recs)
        except Exception:
            pass
    stat_lookup = catchup_stat_lookup
    if auto_commit_records:
        conn_auto = get_db_connection()
        try:
            with conn_auto.cursor() as c_auto:
                for m_dt in missing_past_dates:
                    c_auto.execute("DELETE FROM Position_Log WHERE Target_Date = %s", (m_dt.strftime("%Y-%m-%d"),))
                c_auto.executemany(
                    "INSERT INTO Position_Log (Target_Date, Name, Position, Hours) VALUES (%s, %s, %s, %s)",
                    auto_commit_records
                )
            conn_auto.commit()
            # Refresh all_pos_log_df and stats_df so Seat Statistics & past views immediately reflect auto-committed shifts
            all_pos_log_df = pd.read_sql("SELECT Target_Date, Name, Position, Hours FROM Position_Log WHERE Target_Date < %s", conn_auto, params=(station_today_str,))
            all_pos_log_df.columns = [c.lower() for c in all_pos_log_df.columns] if not all_pos_log_df.empty else ["target_date", "name", "position", "hours"]
            stats_df = pd.read_sql(
                "SELECT Name, Position, SUM(Hours) as Total_Hours FROM Position_Log WHERE Target_Date < %s GROUP BY Name, Position",
                conn_auto,
                params=(station_today_str,)
            )
            stats_df.columns = [c.lower() for c in stats_df.columns] if not stats_df.empty else ["name", "position", "total_hours"]
        finally:
            conn_auto.close()


# --- DYNAMIC ROLLING FORECAST FOR TODAY & FUTURE DATES (INCREMENTAL CACHE) ---
def get_cached_future_stat_lookup(limit_dt):
    """
    Incrementally caches intermediate simulated days (`station_today` .. `limit_dt - 1`) in `st.session_state`
    keyed by `(station_today_str, _data_cache_rev)` so opening popovers or stepping forward across future dates
    reuses already-computed shift projections instead of re-solving 30-180 days of permutations on every click.
    """
    cache_rev = st.session_state.get("_data_cache_rev", 0)
    f_cache = st.session_state.get("_forecast_cache")
    if not isinstance(f_cache, dict) or f_cache.get("today") != station_today_str or f_cache.get("rev") != cache_rev:
        f_cache = {
            "today": station_today_str,
            "rev": cache_rev,
            "snapshots": {station_today_str: copy.deepcopy(stat_lookup)},
            "furthest_dt": station_today,
        }
        st.session_state["_forecast_cache"] = f_cache

    limit_str = limit_dt.strftime("%Y-%m-%d")
    if limit_str in f_cache["snapshots"]:
        return copy.deepcopy(f_cache["snapshots"][limit_str])

    cur_dt = f_cache["furthest_dt"]
    cur_str = cur_dt.strftime("%Y-%m-%d")
    running = copy.deepcopy(f_cache["snapshots"][cur_str])
    while cur_dt < limit_dt:
        try:
            simulate_single_date_roster(cur_dt, running)
        except Exception:
            pass
        cur_dt += datetime.timedelta(days=1)
        f_cache["snapshots"][cur_dt.strftime("%Y-%m-%d")] = copy.deepcopy(running)

    if limit_dt > f_cache["furthest_dt"]:
        f_cache["furthest_dt"] = limit_dt
    return copy.deepcopy(f_cache["snapshots"][limit_str])


effective_stat_lookup = copy.deepcopy(stat_lookup)
roster_generation_error = False
am_roster = get_empty_rigs()
pm_roster = get_empty_rigs()

if target_date < station_today:
    past_other_df = all_pos_log_df[all_pos_log_df['target_date'] < target_date_str] if not all_pos_log_df.empty else pd.DataFrame()
    effective_stat_lookup = {}
    if not past_other_df.empty:
        grp = past_other_df.groupby(['name', 'position'])['hours'].sum().reset_index()
        for _, r in grp.iterrows():
            cn = r['name']
            if cn not in effective_stat_lookup:
                effective_stat_lookup[cn] = {}
            effective_stat_lookup[cn][r['position']] = float(r['hours'])

# Only build the full visual roster and run rolling future forecasts when on Daily Roster.
if selected_page == "📋 Daily Roster":
    if target_date > station_today:
        max_forecast_horizon = station_today + datetime.timedelta(days=180)
        sim_limit = min(target_date, max_forecast_horizon)
        effective_stat_lookup = get_cached_future_stat_lookup(sim_limit)

    try:
        am_rigs_raw, pm_rigs_raw = build_roster_assignment(am_crew, pm_crew, seat_to_override_am, seat_to_override_pm, effective_stat_lookup, partial_leaves, seat_to_override_segments, oos_list_local=oos_list)
        am_roster = apply_cross_staffing_and_watches(am_rigs_raw, db_watches, oos_list, locked_ov_local=seat_to_override_am)
        pm_roster = apply_cross_staffing_and_watches(pm_rigs_raw, db_watches, oos_list, locked_ov_local=seat_to_override_pm)
    except IndexError:
        roster_generation_error = True

    # If viewing/editing a completed past shift (< station_today) on Daily Roster, automatically keep its Position_Log entry synced
    if not roster_generation_error and target_date < station_today:
        _, _, synced_past_records = simulate_single_date_roster(target_date, copy.deepcopy(effective_stat_lookup))
        curr_logged_for_target = all_pos_log_df[all_pos_log_df['target_date'] == target_date_str] if not all_pos_log_df.empty else pd.DataFrame()
        old_tuples = sorted([(r['target_date'], r['name'], r['position'], round(float(r['hours']), 1)) for _, r in curr_logged_for_target.iterrows()])
        new_tuples = sorted([(r[0], r[1], r[2], round(float(r[3]), 1)) for r in synced_past_records])
        if old_tuples != new_tuples:
            conn_sync = get_db_connection()
            try:
                with conn_sync.cursor() as c_sync:
                    c_sync.execute("DELETE FROM Position_Log WHERE Target_Date = %s", (target_date_str,))
                    if synced_past_records:
                        c_sync.executemany(
                            "INSERT INTO Position_Log (Target_Date, Name, Position, Hours) VALUES (%s, %s, %s, %s)",
                            synced_past_records
                        )
                conn_sync.commit()
                stats_df = pd.read_sql(
                    "SELECT Name, Position, SUM(Hours) as Total_Hours FROM Position_Log WHERE Target_Date < %s GROUP BY Name, Position",
                    conn_sync,
                    params=(station_today_str,)
                )
                stats_df.columns = [c.lower() for c in stats_df.columns] if not stats_df.empty else ["name", "position", "total_hours"]
            finally:
                conn_sync.close()


# --- OT Shortage Calculation Engine (Per-Person Clamped Skyline Decomposition) ---
def compute_date_skyline_headcount(eval_dt, include_admin_cap_at_9=False):
    """
    Computes the 240-slice (6-minute resolution across 0700-0700) headcount array for `eval_dt`,
    tracking presence strictly per person (`0` or `1` per slice) so overlapping Admin/Trade/OT
    windows or subsequent leave entries never double-count a single firefighter.
    When `include_admin_cap_at_9=True` (used for Leave Calendar manning display), available weekday
    Admin personnel only supplement manning up to 9 (matching Daily Roster behavior).
    """
    d_str = eval_dt.strftime("%Y-%m-%d")
    s_mod = (eval_dt - anchor_date).days % 3
    d_shift = "A" if s_mod == 0 else ("B" if s_mod == 1 else "C")
    wk_idx = eval_dt.weekday()

    day_leaves_local = all_leave_df[all_leave_df['target_date'] == d_str] if not all_leave_df.empty else pd.DataFrame()
    day_ot_local = all_ot_df[all_ot_df['target_date'] == d_str] if not all_ot_df.empty else pd.DataFrame()
    day_trades_1 = all_trades_df[all_trades_df['date_1'] == d_str] if not all_trades_df.empty else pd.DataFrame()
    day_trades_2 = all_trades_df[all_trades_df['date_2'] == d_str] if not all_trades_df.empty else pd.DataFrame()

    core_presence_map = {}
    admin_presence_map = {}

    def _ensure_person_vec(target_map, p_key):
        c_key = clean_display_name(p_key)
        if c_key not in target_map:
            target_map[c_key] = [0] * 240
        return target_map[c_key]

    # 1. Base scheduled shift & weekday Admin presence
    for _, p in all_personnel_df.iterrows():
        name = clean_display_name(p['name'])
        if not is_person_active_on_date(name, d_str):
            continue
        p_shift, sched = get_effective_assignment_on_date(name, d_str)
        is_core = bool(p.get('core_manning', True))
        staffs_trucks_flag = bool(p.get('staffs_trucks', True))
        is_admin_member = (sched.lower() == 'admin' or p_shift.upper() == 'ADMIN')

        if not staffs_trucks_flag:
            continue
        if not is_core and not is_admin_member:
            continue

        if p_shift == d_shift:
            vec = _ensure_person_vec(core_presence_map, name)
            for i in range(240):
                vec[i] = 1
        elif is_admin_member and wk_idx < 5:
            p_eff_row = dict(p)
            p_eff_row['shift'] = p_shift
            target_m = admin_presence_map if include_admin_cap_at_9 else core_presence_map
            vec = _ensure_person_vec(target_m, name)
            upper_bound = 240 if is_admin_pm_active(p_eff_row, wk_idx, d_str) else 80
            for i in range(upper_bound):
                vec[i] = 1

    # 2. Apply Shift Trades (person trading off -> 0; person working trade -> 1 in core_presence_map)
    for _, t in day_trades_1.iterrows():
        s_idx, e_idx = get_shift_slice_bounds(t['start_time'], t['end_time'], t['total_hours'])
        off_n = clean_display_name(t['name_1'])
        wrk_n = clean_display_name(t['name_2'])
        for m in (core_presence_map, admin_presence_map):
            if off_n in m:
                for i in range(s_idx, e_idx):
                    m[off_n][i] = 0
        if wrk_n:
            w_vec = _ensure_person_vec(core_presence_map, wrk_n)
            for i in range(s_idx, e_idx):
                w_vec[i] = 1
            if wrk_n in admin_presence_map:
                for i in range(s_idx, e_idx):
                    admin_presence_map[wrk_n][i] = 0

    for _, t in day_trades_2.iterrows():
        s_idx, e_idx = get_shift_slice_bounds(t['start_time'], t['end_time'], t['total_hours'])
        off_n = clean_display_name(t['name_2'])
        wrk_n = clean_display_name(t['name_1'])
        for m in (core_presence_map, admin_presence_map):
            if off_n in m:
                for i in range(s_idx, e_idx):
                    m[off_n][i] = 0
        if wrk_n:
            w_vec = _ensure_person_vec(core_presence_map, wrk_n)
            for i in range(s_idx, e_idx):
                w_vec[i] = 1
            if wrk_n in admin_presence_map:
                for i in range(s_idx, e_idx):
                    admin_presence_map[wrk_n][i] = 0

    # 3. Apply Overtime / Guard Duty (clamped to 1 per person; moves any overlapping Admin slice into core)
    for idx_ot, o in day_ot_local.iterrows():
        s_idx, e_idx = get_shift_slice_bounds(o['start_time'], o['end_time'], o['total_hours'])
        ot_n = clean_display_name(o['name'])
        if not ot_n:
            ot_n = f"__ot_{idx_ot}"
        o_vec = _ensure_person_vec(core_presence_map, ot_n)
        for i in range(s_idx, e_idx):
            o_vec[i] = 1
        if ot_n in admin_presence_map:
            for i in range(s_idx, e_idx):
                admin_presence_map[ot_n][i] = 0

    # 4. Apply Leave LAST so any person on leave during [s_idx, e_idx] is strictly 0 in all maps
    for _, l in day_leaves_local.iterrows():
        s_idx, e_idx = get_shift_slice_bounds(l['start_time'], l['end_time'], l['total_hours'])
        lv_n = clean_display_name(l['name'])
        for m in (core_presence_map, admin_presence_map):
            if lv_n in m:
                for i in range(s_idx, e_idx):
                    m[lv_n][i] = 0

    # 5. Sum clamped [0/1] per-person vectors across all 240 slices
    hc = [0] * 240
    for vec in core_presence_map.values():
        for i in range(240):
            if vec[i]:
                hc[i] += 1

    if include_admin_cap_at_9 and admin_presence_map:
        for i in range(240):
            if hc[i] < 9:
                avail_adm = sum(1 for avec in admin_presence_map.values() if avec[i])
                hc[i] += min(9 - hc[i], avail_adm)

    return hc


headcount = compute_date_skyline_headcount(target_date, include_admin_cap_at_9=False)

shortage = [0] * 240
for i in range(240):
    shortage[i] = max(0, 9 - headcount[i])

ot_shifts = []
while max(shortage) > 0:
    start_idx = -1
    for i in range(240):
        if shortage[i] > 0:
            start_idx = i
            break

    end_idx = start_idx
    while end_idx < 240 and shortage[end_idx] > 0:
        end_idx += 1

    for i in range(start_idx, end_idx):
        shortage[i] -= 1

    hrs = (end_idx - start_idx) * 0.1
    ot_shifts.append((hrs, start_idx, end_idx))


def format_shift_time(idx):
    decimal_hr = idx * 0.1
    real_hr = decimal_hr + 7.0
    if real_hr >= 24.0:
        real_hr -= 24.0
    h = int(real_hr)
    m = int(round((real_hr - h) * 60))
    if m == 60:
        h += 1
        m = 0
    if h == 24:
        h = 0
    return f"{h:02d}{m:02d}"


shift_counts = {}
for hrs, s_idx, e_idx in ot_shifts:
    hrs_int = int(hrs) if hrs % 1 == 0 else round(hrs, 1)
    s_time = format_shift_time(s_idx)
    e_time = format_shift_time(e_idx)

    key = (hrs_int, s_time, e_time)
    shift_counts[key] = shift_counts.get(key, 0) + 1

ot_sub_list = []
total_ot_needed_count = 0
sorted_keys = sorted(shift_counts.keys(), key=lambda x: (-x[0], x[1]))

for k in sorted_keys:
    hrs_int, s_time, e_time = k
    count = shift_counts[k]
    total_ot_needed_count += count
    for _ in range(count):
        ot_sub_list.append(f"⚠️ {s_time}-{e_time} ({hrs_int}h)")

ot_needed_disp = " + ".join([f"{shift_counts[k]}x {k[0]}h" for k in sorted_keys]) if shift_counts else "0 Shifts"

scheduled_ot_list = []
if not ot_df.empty:
    for _, o in ot_df.iterrows():
        hrs = int(o['total_hours']) if o['total_hours'] % 1 == 0 else o['total_hours']
        clean_name = clean_display_name(o['name'])
        scheduled_ot_list.append(f"✅ {clean_name}: {o['start_time']}-{o['end_time']} ({hrs}h)")

scheduled_leave_list = []
scheduled_leave_ui_list = []
if not leave_df.empty:
    for _, l in leave_df.iterrows():
        hrs = int(l['total_hours']) if l['total_hours'] % 1 == 0 else l['total_hours']
        scheduled_leave_list.append(f"{l['name']} ({hrs}h)")
        l_icon = get_icon(l['leave_type'])
        scheduled_leave_ui_list.append(f"{l_icon} {l['name']}: {l['start_time']}-{l['end_time']} ({hrs}h)")

day_trades_roster = []
scheduled_trades_list = []
scheduled_trades_ui_list = []
if not all_trades_df.empty:
    for _, t in all_trades_df.iterrows():
        hrs = int(t['total_hours']) if float(t['total_hours']) % 1 == 0 else t['total_hours']
        t_span = f"{t['start_time']}-{t['end_time']}" if float(t['total_hours']) < 24 else "0700-0700"
        if t['date_1'] == target_date_str:
            day_trades_roster.append(t)
            scheduled_trades_list.append(f"{t['name_2']} for {t['name_1']} ({hrs}h)")
            scheduled_trades_ui_list.append(f"🔀 {t['name_2']} ➔ {t['name_1']}: {t_span} ({hrs}h)")
        elif t['date_2'] == target_date_str:
            day_trades_roster.append(t)
            scheduled_trades_list.append(f"{t['name_1']} for {t['name_2']} ({hrs}h)")
            scheduled_trades_ui_list.append(f"🔀 {t['name_1']} ➔ {t['name_2']}: {t_span} ({hrs}h)")

scheduled_leave_str = ", ".join(scheduled_leave_list) if scheduled_leave_list else "None"
scheduled_ot_str = ", ".join([s.split(":")[0].replace("✅ ", "") for s in scheduled_ot_list]) if scheduled_ot_list else "None"
scheduled_trades_str = ", ".join(scheduled_trades_list) if scheduled_trades_list else "None"

def _count_crew_present_at_slice(crew_list_local, slice_idx_chk):
    cnt_val = 0
    for member_obj in crew_list_local:
        raw_n = str(member_obj["Name"])
        cn = clean_display_name(raw_n)
        if "(OT)" in raw_n or "(Guard)" in raw_n:
            if not ot_df.empty:
                m_rows = ot_df[ot_df['name'].apply(clean_display_name) == cn]
                if not m_rows.empty:
                    if not any(
                        get_shift_slice_bounds(r['start_time'], r['end_time'], r['total_hours'])[0]
                        <= slice_idx_chk
                        < get_shift_slice_bounds(r['start_time'], r['end_time'], r['total_hours'])[1]
                        for _, r in m_rows.iterrows()
                    ):
                        continue
        elif "(Trade)" in raw_n:
            if not all_trades_df.empty:
                t_cond = (
                    ((all_trades_df['date_1'] == target_date_str) & (all_trades_df['name_2'].apply(clean_display_name) == cn))
                    | ((all_trades_df['date_2'] == target_date_str) & (all_trades_df['name_1'].apply(clean_display_name) == cn))
                )
                t_rows = all_trades_df[t_cond]
                if not t_rows.empty:
                    if not any(
                        get_shift_slice_bounds(r['start_time'], r['end_time'], r['total_hours'])[0]
                        <= slice_idx_chk
                        < get_shift_slice_bounds(r['start_time'], r['end_time'], r['total_hours'])[1]
                        for _, r in t_rows.iterrows()
                    ):
                        continue
        abs_m = today_absence_masks.get(cn)
        if abs_m and abs_m[slice_idx_chk] == 1:
            continue
        cnt_val += 1
    return cnt_val

total_on_duty_am = _count_crew_present_at_slice(am_crew, 0)
total_on_duty_pm = _count_crew_present_at_slice(pm_crew, 80)

if total_on_duty_am == total_on_duty_pm:
    manning_disp = str(total_on_duty_am)
else:
    manning_disp = f"{total_on_duty_am} ➔ {total_on_duty_pm}"

if not roster_generation_error:
    excluded_watches = {
        am_roster["CH-222"]["AC"], pm_roster["CH-222"]["AC"],
        am_roster["E-221"]["Station Captain"], pm_roster["E-221"]["Station Captain"],
        am_roster["ARO"]["0700-1200 (Float)"], pm_roster["ARO"]["0700-1200 (Float)"]
    }
    eligible_aro_names = sorted([
        name for name in all_on_duty
        if name not in excluded_watches
        and name not in ["", "VACANT"]
        and is_seat_allowed(name, "ARO", "0700-1200 (Float)")
    ])
else:
    eligible_aro_names = []


day_of_week = target_date.strftime("%A")
daily_details = {
    "Monday": [
        {"Pos_Name": "Rescue Driver", "Rig": "R-221", "Seat": "Driver/Operator", "Task": "Kitchen and dayrooms; deep cleaning of outside grill (drip tray, grates, burners) and outside cabinet"},
        {"Pos_Name": "Rescue Crew Chief", "Rig": "R-221", "Seat": "Crew Chief", "Task": "Hallways; front entranceways (including inside/outside windows); First-aid / Lactation room"},
        {"Pos_Name": "Alarm Room Operator (ARO)", "Rig": "ARO", "Seat": "0700-1200 (Float)", "Task": "Alarm room (cleaning, dusting, windows, and trash)"}
    ],
    "Tuesday": [
        {"Pos_Name": "Rescue Backseat", "Rig": "R-221", "Seat": "Firefighter 1", "Task": "Bathrooms, locker rooms, and shower rooms (both Crew and Admin)"},
        {"Pos_Name": "Crash 1 (Engine Driver)", "Rig": "Crash-1", "Seat": "Driver", "Task": "Hallways; all offices (Chief, A/C’s, Captain, Training Chief, training room); laundry room; weight room (including dusting and windows inside/outside)"}
    ],
    "Wednesday": [
        {"Pos_Name": "Crash 3 (Backseat 1)", "Rig": "Crash-3", "Seat": "Driver", "Task": "Vehicle exteriors (wash all vehicles)"},
        {"Pos_Name": "Crash 8 (Backseat 2)", "Rig": "Crash-8", "Seat": "Driver", "Task": "Vehicle interiors (clean compartments, tools, and inside personnel areas)"}
    ],
    "Thursday": [
        {"Pos_Name": "Crash 4 (Engine Crew Chief)", "Rig": "Crash-4", "Seat": "Driver", "Task": "Apparatus stalls (clean stalls, stall door windows inside/out, and stall ramps)"},
        {"Pos_Name": "Crash 1 (Engine Driver)", "Rig": "Crash-1", "Seat": "Driver", "Task": "Specialty storage & maintenance rooms (PPE Storage, Infectious Disease room, Agent/Hose Storage, Extinguisher Maintenance, SCBA Maintenance, and Alarm Room storage areas)"},
        {"Pos_Name": "Crash 8 (Backseat 2)", "Rig": "Crash-8", "Seat": "Driver", "Task": "Cut grass and maintain station grounds"}
    ],
    "Friday": [
        {"Pos_Name": "Rescue Crew Chief", "Rig": "R-221", "Seat": "Crew Chief", "Task": "Flight-line extinguisher check"},
        {"Pos_Name": "Rescue Driver & Crash 1 (Engine Driver)", "Rig": "Multiple", "Seat": ["R-221 Driver/Operator", "Crash-1 Driver"], "Task": "Ballistic vests inspections & AF Form 1071 sign-off"},
        {"Pos_Name": "All Drivers (Crash & Rescue Drivers)", "Rig": "Multiple", "Seat": ["Crash-4 Driver", "Crash-1 Driver", "Crash-3 Driver", "Crash-8 Driver", "R-221 Driver/Operator"], "Task": "Truck operational checks (ARFF and apparatus operational checkouts)"}
    ]
}


def resolve_detail_names(rig, seat_def):
    if roster_generation_error:
        return "VACANT"
    if rig == "Multiple":
        found = []
        for s in seat_def:
            r, p = s.split(" ", 1)
            n = am_roster.get(r, {}).get(p, "")
            if not n and r.startswith("Crash"):
                n = am_roster.get(r, {}).get("Crew Chief" if p == "Driver" else "Driver", "")
            if n and n != "VACANT":
                found.append(n)
        return ", ".join(found) if found else "VACANT"
    else:
        n = am_roster.get(rig, {}).get(seat_def, "")
        if not n and rig.startswith("Crash"):
            n = am_roster.get(rig, {}).get("Crew Chief" if seat_def == "Driver" else "Driver", "")
        return n if n and n != "VACANT" else "VACANT"


def is_recurring_reminder_due(rem_row, check_dt):
    if not bool(rem_row.get('active', True)):
        return False
    rtype = str(rem_row.get('rule_type', '') or '').strip()
    try:
        d_val = int(rem_row.get('day_val', 1) or 1)
    except Exception:
        d_val = 1
    w_val = str(rem_row.get('weekday_val', 'Monday') or 'Monday').strip()
    w_name = check_dt.strftime("%A")

    if rtype == "Monthly (Day of Month)":
        return check_dt.day == d_val
    elif rtype == "Monthly on 1st, 2nd & 3rd (All 3 Shifts)":
        return check_dt.day in (1, 2, 3)
    elif rtype == "Weekly (Day of Week)":
        return w_name.lower() == w_val.lower()
    elif rtype == "Monthly (1st Weekday of Month)":
        return w_name.lower() == w_val.lower() and 1 <= check_dt.day <= 7
    elif rtype == "Every Shift (Daily)":
        return True
    return False


due_reminders_details = []
due_reminders_events = []
if not recurring_reminders_df.empty:
    for _, rem in recurring_reminders_df.iterrows():
        if is_recurring_reminder_due(rem, target_date):
            sec = str(rem.get('display_section', 'Station Details') or 'Station Details')
            if sec == "Events & Training":
                due_reminders_events.append(rem)
            else:
                due_reminders_details.append(rem)

station_details_items = []
if day_of_week in daily_details:
    for d in daily_details[day_of_week]:
        assigned_names = resolve_detail_names(d["Rig"], d["Seat"])
        station_details_items.append(f"<li><b>{d['Task']}</b> — Assigned: {d['Pos_Name']} ({assigned_names})</li>")

for rem in due_reminders_details:
    r_assign = str(rem.get('assigned_to', '') or 'All On-Duty Crew').strip()
    station_details_items.append(f"<li>🔔 <b>[Recurring Reminder] {rem['title']}</b> — Assigned: {r_assign}</li>")

if not extra_details_df.empty:
    for _, exd in extra_details_df.iterrows():
        ex_assign = str(exd.get('assigned_to', '') or 'All On-Duty Crew').strip()
        station_details_items.append(f"<li>➕ <b>[Extra Detail] {exd['task']}</b> — Assigned: {ex_assign}</li>")

if station_details_items:
    station_details_html = "".join(station_details_items)
else:
    station_details_html = "<li>No specific station deep-cleaning details are officially assigned.</li>"

events_items = []
day_events = events_df[events_df['target_date'] == target_date_str] if not events_df.empty else pd.DataFrame()
if not day_events.empty:
    for _, ev in day_events.iterrows():
        ev_icon = get_event_icon(ev.get('event_type'))
        t_span = format_event_time_span(ev.get('start_time'), ev.get('end_time'))
        time_part = f" | {t_span}" if t_span else ""
        inst = f" (Instructor: {ev['instructor']})" if pd.notna(ev.get('instructor')) and str(ev.get('instructor')).strip() not in ["", "-- None --", "-"] else ""
        ev_type_s = str(ev.get('event_type') or '').strip()
        ev_desc_s = str(ev.get('description') or '').strip()
        if not ev_desc_s or ev_desc_s.lower() == ev_type_s.lower():
            events_items.append(f"<li>{ev_icon} <b>{ev_type_s}</b>{time_part}{inst}</li>")
        else:
            events_items.append(f"<li>{ev_icon} <b>{ev_type_s}:</b> {ev_desc_s}{time_part}{inst}</li>")

for rem in due_reminders_events:
    r_assign = str(rem.get('assigned_to', '') or 'All On-Duty Crew').strip()
    events_items.append(f"<li>🔔 <b>[Recurring Reminder] {rem['title']}</b> ({r_assign})</li>")

if events_items:
    events_html = "".join(events_items)
else:
    events_html = "<li>No events logged for this date.</li>"

current_daily_note = str(daily_notes_df.iloc[0]['notes_text'] or "").strip() if not daily_notes_df.empty else ""
current_note_author = str(daily_notes_df.iloc[0].get('updated_by') or "") if not daily_notes_df.empty else ""
current_note_time = str(daily_notes_df.iloc[0].get('updated_at') or "") if not daily_notes_df.empty else ""

if current_daily_note:
    safe_note_html = (
        current_daily_note
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )
    print_notes_block_html = f"<div class='details notes-col'><h3>📌 Daily Shift Notes / Pass-On</h3><div class='notes-content'>{safe_note_html}</div></div>"
else:
    print_notes_block_html = ""



# --- 4. STREAMLIT VISUALS & PAGES ---
if roster_generation_error:
    st.title("🚒 Rickenbacker Fire Department Management")
    st.error("🚨 **Assignment Conflict Detected:** You have locked too many positions manually. The automated algorithm has run out of available personnel and cannot complete the roster. Please delete a manual override below to free up a seat.")
    st.subheader("🔧 Active Overrides")
    if overrides_df.empty:
        st.info("No active overrides.")
    else:
        for _, ov in overrides_df.iterrows():
            with st.container(border=True):
                cols = st.columns([4, 1])
                per_disp = format_override_period_badge(ov.get('period', 'FULL'))
                cols[0].markdown(f"**{ov['name']}** ➡️ {ov['seat']} *({per_disp})*")
                if can_edit_roster:
                    if cols[1].button("🗑 Delete to Unblock", key=f"err_del_ov_{ov['id']}", use_container_width=True, type="primary"):
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ov['id'],))
                            log_audit_event(c, "Seat Lock Removed", target_date_str, f"Unblocked conflict: Removed lock {ov['name']} -> {ov['seat']} ({per_disp})")
                            conn.commit()
                        finally:
                            conn.close()
                        st.rerun()
                else:
                    cols[1].caption("🔒 Unlock Access to edit")
    st.stop()


st.title("🚒 Rickenbacker Fire Department Management")

# Dynamic Year Options for Calendars
current_yr = get_station_today().year
dynamic_years = sorted(list(set(range(min(2025, current_yr - 1), max(2028, current_yr + 4))).union({target_date.year})))

# ==========================================
# PAGE 1: DAILY ROSTER
# ==========================================
if selected_page == "📋 Daily Roster":
    day_of_week_upper = target_date.strftime("%A").upper()
    st.markdown(f"<h2 style='color:{top_shift_color}; margin-top: -15px;'>{day_of_week_upper}, {target_date_str} ({selected_shift})</h2>", unsafe_allow_html=True)

    effective_today_notices = []
    if not shift_transfers_df.empty:
        tr_today = shift_transfers_df[shift_transfers_df['effective_date'] == target_date_str]
        for _, tr_r in tr_today.iterrows():
            effective_today_notices.append(f"🔄 **Shift Reassignment Effective Today:** {tr_r['name']} ({tr_r['old_shift']}-Shift ➔ {tr_r['new_shift']}-Shift)")
    for _, p_r in all_personnel_df.iterrows():
        if str(p_r.get('start_date', '') or '').strip() == target_date_str:
            eff_s_today, _ = get_effective_assignment_on_date(p_r['name'], target_date_str)
            effective_today_notices.append(f"🆕 **New Hire Start Date:** {p_r['name']} ({eff_s_today}-Shift)")
    if target_date_str == MCNAMARA_THU_EFFECTIVE_DATE:
        effective_today_notices.append("📅 **Admin 24h Shift Change Effective Today:** McNamara's 24-hour shift permanently moves from Tuesday ➔ Thursday.")
    if effective_today_notices:
        st.info("  \n".join(effective_today_notices))

    col1, col2, col3, col4, col5 = st.columns([1.0, 1.15, 1.25, 1.25, 1.25])
    with col1:
        st.metric("Total On-Duty (0700 / 1500)", manning_disp)
    with col2:
        st.metric("Overtime Needed", f"{total_ot_needed_count} Shifts")
        if total_ot_needed_count > 0:
            st.markdown(f"<div style='font-size: 0.85em; color: #d32f2f; line-height: 1.4; margin-top: -10px;'>{'<br>'.join(ot_sub_list)}</div>", unsafe_allow_html=True)
        else:
            st.markdown("<div style='font-size: 0.85em; color: #2e7d32; margin-top: -10px;'>Fully Staffed</div>", unsafe_allow_html=True)

    with col3:
        st.metric("Scheduled OT", f"{len(ot_df)} Filled")
        if not ot_df.empty:
            st.markdown(f"<div style='font-size: 0.85em; color: #1565C0; line-height: 1.4; margin-top: -10px;'>{'<br>'.join(scheduled_ot_list)}</div>", unsafe_allow_html=True)
        else:
            st.markdown("<div style='font-size: 0.85em; color: #757575; margin-top: -10px;'>None</div>", unsafe_allow_html=True)

    with col4:
        st.metric("Scheduled Leave", f"{len(leave_df)} Off")
        if scheduled_leave_ui_list:
            st.markdown(f"<div style='font-size: 0.85em; color: #e65100; line-height: 1.4; margin-top: -10px;'>{'<br>'.join(scheduled_leave_ui_list)}</div>", unsafe_allow_html=True)
        else:
            st.markdown("<div style='font-size: 0.85em; color: #757575; margin-top: -10px;'>None</div>", unsafe_allow_html=True)

    with col5:
        st.metric("Shift Trades", f"{len(day_trades_roster)} Active")
        if scheduled_trades_ui_list:
            st.markdown(f"<div style='font-size: 0.85em; color: #6a1b9a; line-height: 1.4; margin-top: -10px;'>{'<br>'.join(scheduled_trades_ui_list)}</div>", unsafe_allow_html=True)
        else:
            st.markdown("<div style='font-size: 0.85em; color: #757575; margin-top: -10px;'>None</div>", unsafe_allow_html=True)

    st.markdown("<hr style='margin: 0.5em 0;'>", unsafe_allow_html=True)

    # --- PRINT LAYOUT GENERATOR ---
    def render_print_rig(rig_name):
        status = app_status_dict.get(rig_name, "In Service")
        is_oos = status != "In Service"
        badge = " <span style='font-size: 10px; background: #d32f2f; color: white; padding: 1px 4px; border-radius: 3px; vertical-align: middle;'>OOS</span>" if is_oos else ""

        html = f"<div class='box'><h4>{rig_name}{badge}</h4>"
        for position in am_roster[rig_name]:
            raw_am = am_roster[rig_name][position]
            raw_pm = pm_roster[rig_name][position]
            seat_key_chk = f"{rig_name} | {position}"
            if position == "Firefighter" and (rig_name.startswith("Crash") or rig_name in temp_rigs):
                if raw_am in ["", "VACANT"] and raw_pm in ["", "VACANT"] and seat_key_chk not in seat_to_override_segments:
                    continue
            chain = resolve_seat_chain_for_date(
                rig_name, position, am_roster, pm_roster, seat_to_override_segments,
                target_date_str, ot_df, all_trades_df, leave_df
            )
            chain_html = format_seat_chain_text(chain, html_mode=True)
            html += f"<div class='seat'><b>{position}:</b> <span>{chain_html}</span></div>"
        html += "</div>"
        return html

    col3_html = render_print_rig("Crash-1") + render_print_rig("Crash-3") + render_print_rig("Crash-4") + render_print_rig("Crash-8")
    for tr in temp_rigs:
        col3_html += render_print_rig(tr)

    print_html = f"""
    <html><head><style>
        * {{ box-sizing: border-box; }}
        @media print {{
            @page {{ size: letter landscape; margin: 0.26in 0.32in; }}
            html, body {{
                background: #fff !important;
                margin: 0 !important;
                padding: 0 !important;
                print-color-adjust: exact;
                -webkit-print-color-adjust: exact;
            }}
            .roster-page {{
                width: 100% !important;
                min-height: 7.62in !important;
                margin: 0 !important;
                padding: 0 !important;
                box-shadow: none !important;
            }}
        }}
        body {{
            font-family: Arial, sans-serif;
            font-size: 14px;
            margin: 0;
            padding: 16px;
            background: #eef1f5;
            color: #000;
        }}
        .roster-page {{
            width: 10.36in;
            min-height: 7.62in;
            margin: 0 auto;
            padding: 14px;
            background: #fff;
            box-shadow: 0 2px 12px rgba(0, 0, 0, 0.14);
            display: flex;
            flex-direction: column;
            gap: 9px;
        }}
        h2 {{
            text-align: center;
            margin: 0;
            font-size: 23px;
            letter-spacing: 0.3px;
            color: #000;
        }}
        h3 {{
            margin: 0 0 6px 0;
            border-bottom: 2px solid #000;
            padding-bottom: 3px;
            font-size: 16px;
            color: #000;
        }}
        .summary {{
            display: flex;
            justify-content: space-around;
            flex-wrap: wrap;
            gap: 8px 16px;
            font-weight: bold;
            font-size: 14px;
            background: #e2e5e9;
            padding: 9px 12px;
            border-radius: 5px;
            border: 1.5px solid #000;
        }}
        .trucks {{
            display: flex;
            justify-content: space-between;
            gap: 12px;
            flex: 1.35 1 auto;
        }}
        .col {{
            flex: 1;
            display: flex;
            flex-direction: column;
            gap: 10px;
        }}
        .box {{
            border: 1.5px solid #000;
            padding: 8px 11px;
            border-radius: 5px;
            page-break-inside: avoid;
            background: #fff;
            flex: 1 1 auto;
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
        }}
        .box h4 {{
            margin: 0 0 6px 0;
            color: #000;
            font-size: 16.5px;
            border-bottom: 1.5px solid #bbb;
            padding-bottom: 3px;
        }}
        .seat {{
            display: flex;
            justify-content: space-between;
            gap: 8px;
            margin-bottom: 5px;
            font-size: 13.5px;
            line-height: 1.35;
        }}
        .seat:last-child {{
            margin-bottom: 0;
        }}
        .bottom-section {{
            display: flex;
            gap: 12px;
            page-break-inside: avoid;
            align-items: stretch;
            flex: 1 0 auto;
        }}
        .details {{
            flex: 1.15;
            border: 1.5px solid #000;
            padding: 9px 12px;
            border-radius: 5px;
            background: #fff;
            font-size: 13px;
            line-height: 1.4;
        }}
        .events-col {{ flex: 0.9; }}
        .notes-col {{ flex: 0.95; }}
        .notes-content {{
            font-size: 13px;
            line-height: 1.42;
            margin-top: 4px;
            white-space: normal;
        }}
        ul {{
            margin-top: 4px;
            padding-left: 20px;
            margin-bottom: 0;
        }}
        li {{
            margin-bottom: 5px;
        }}
        li:last-child {{
            margin-bottom: 0;
        }}
        .print-footer {{
            text-align: right;
            margin-top: -2px;
            flex: 0 0 auto;
            page-break-inside: avoid;
        }}
        .print-footer-date {{
            display: inline-block;
            white-space: nowrap;
            font-size: 14.5px;
            font-weight: 800;
            letter-spacing: 0.3px;
            color: #000;
            background: #e2e5e9;
            border: 1.5px solid #000;
            padding: 3px 10px;
            border-radius: 4px;
        }}
    </style>
    <script>
        function fitAndPrint() {{
            var page = document.querySelector('.roster-page');
            if (page) {{
                // Temporarily measure natural height without forced min-height so normal days don't shrink
                var savedMinH = page.style.minHeight;
                page.style.minHeight = 'auto';
                var naturalHeight = page.scrollHeight;
                var maxSinglePagePx = 738; // ~7.69in at 96dpi (fits US Letter landscape with 0.26in margins + bottom-right date footer)
                if (naturalHeight > maxSinglePagePx) {{
                    var scaleFactor = Math.max(0.72, maxSinglePagePx / naturalHeight);
                    document.body.style.zoom = scaleFactor;
                }} else {{
                    page.style.minHeight = savedMinH;
                }}
            }}
            window.print();
        }}
    </script>
    </head>
    <body onload="fitAndPrint()">
        <div class="roster-page">
            <h2>Rickenbacker Fire Dept Daily Roster - {day_of_week_upper}, {target_date_str} ({selected_shift})</h2>
            <div class="summary">
                <div>Total On-Duty: {manning_disp}</div>
                <div>OT Needed: {ot_needed_disp}</div>
                <div>Scheduled OT: {scheduled_ot_str}</div>
                <div>Scheduled Leave: {scheduled_leave_str}</div>
                <div>Shift Trades: {scheduled_trades_str}</div>
            </div>
            <div class="trucks">
                <div class="col">{render_print_rig("CH-222")}{render_print_rig("R-221")}{render_print_rig("Tanker")}</div>
                <div class="col">{render_print_rig("E-221")}{render_print_rig("ARO")}</div>
                <div class="col">{col3_html}</div>
            </div>
            <div class="bottom-section">
                <div class="details"><h3>🧹 Station Details</h3><ul>{station_details_html}</ul></div>
                <div class="details events-col"><h3>📆 Events & Training</h3><ul>{events_html}</ul></div>
                {print_notes_block_html}
            </div>
            <div class="print-footer">
                <span class="print-footer-date">{day_of_week_upper}, {target_date_str} ({selected_shift})</span>
            </div>
        </div>
    </body></html>
    """

    btn_col1, btn_col2 = st.columns([8, 2])
    with btn_col2:
        st.download_button(
            "🖨️ Print Daily Roster",
            data=print_html,
            file_name=f"RFD_Roster_{target_date_str}.html",
            mime="text/html",
            use_container_width=True
        )

    rig_col1, rig_col2, rig_col3 = st.columns(3)
    color_map = {"error": "#d32f2f", "success": "#2e7d32", "info": "#0288d1", "warning": "#ed6c02"}

    def display_rig(rig_name, box_type):
        status = app_status_dict.get(rig_name, "In Service")
        is_oos = status != "In Service"
        badge = f" <span style='font-size: 0.6em; background: #d32f2f; color: white; padding: 2px 6px; border-radius: 4px; vertical-align: middle; margin-left: 8px;'>{status}</span>" if is_oos else ""

        with st.container(border=True):
            st.markdown(f"<h4 style='color: {color_map.get(box_type, '#0288d1')}; margin-top: 0; padding-bottom: 0;'>{rig_name}{badge}</h4>", unsafe_allow_html=True)
            for position in am_roster[rig_name]:
                am_name, pm_name = am_roster[rig_name][position], pm_roster[rig_name][position]
                seat_name = f"{rig_name} | {position}"
                existing_segs = seat_to_override_segments.get(seat_name, [])

                if position == "Firefighter" and (rig_name.startswith("Crash") or rig_name in temp_rigs):
                    if am_name in ["", "VACANT"] and pm_name in ["", "VACANT"] and not existing_segs:
                        continue

                chain = resolve_seat_chain_for_date(
                    rig_name, position, am_roster, pm_roster, seat_to_override_segments,
                    target_date_str, ot_df, all_trades_df, leave_df
                )
                chain_text = format_seat_chain_text(chain, html_mode=False)
                disp_text = f"**{position}:** {chain_text}"

                is_locked = len(existing_segs) > 0
                if is_locked:
                    disp_text = "🔒 " + disp_text

                if rig_name == "ARO" and position != "0700-1200 (Float)":
                    st.markdown(disp_text)
                    continue

                if can_edit_roster:
                    c1, c2 = st.columns([7, 2])
                    c1.markdown(disp_text)
                    pop_icon = " 🔒 " if is_locked else " ⚙️ "
                    with c2.popover(pop_icon, use_container_width=True):
                        st.markdown(f"**{rig_name} — {position}**")
                        options_first = ["-- Auto --", "VACANT"] + on_duty_dropdown_list
                        options_relief = ["-- None --", "-- Auto --", "VACANT"] + on_duty_dropdown_list
                        for _, s_nm, _ in existing_segs:
                            if s_nm and s_nm not in options_first:
                                options_first.append(s_nm)
                            if s_nm and s_nm not in options_relief:
                                options_relief.append(s_nm)

                        curr_p1 = existing_segs[0][1] if len(existing_segs) >= 1 else "-- Auto --"
                        curr_p2 = existing_segs[1][1] if len(existing_segs) >= 2 else "-- None --"
                        curr_t2 = "Auto" if (len(existing_segs) < 2 or existing_segs[1][2] == "AUTO") else existing_segs[1][2]
                        curr_p3 = existing_segs[2][1] if len(existing_segs) >= 3 else "-- None --"
                        curr_t3 = "Auto" if (len(existing_segs) < 3 or existing_segs[2][2] == "AUTO") else existing_segs[2][2]
                        curr_p4 = existing_segs[3][1] if len(existing_segs) >= 4 else "-- None --"
                        curr_t4 = "Auto" if (len(existing_segs) < 4 or existing_segs[3][2] == "AUTO") else existing_segs[3][2]

                        new_p1 = st.selectbox(
                            "1st Person (0700 Start)",
                            options_first,
                            index=options_first.index(curr_p1) if curr_p1 in options_first else 0,
                            key=f"ov_s1_{rig_name}_{position}"
                        )

                        r2_c1, r2_c2 = st.columns([2.3, 1])
                        new_p2 = r2_c1.selectbox(
                            "2nd Person (Relief 1)",
                            options_relief,
                            index=options_relief.index(curr_p2) if curr_p2 in options_relief else 0,
                            key=f"ov_s2_{rig_name}_{position}"
                        )
                        new_t2 = r2_c2.text_input(
                            "Time",
                            value=curr_t2,
                            placeholder="Auto",
                            help="Leave as 'Auto' to detect time from OT/Leave/Trade automatically, or type 4-digit time (e.g. 1500).",
                            key=f"ov_t2_{rig_name}_{position}"
                        )

                        r3_c1, r3_c2 = st.columns([2.3, 1])
                        new_p3 = r3_c1.selectbox(
                            "3rd Person (Relief 2)",
                            options_relief,
                            index=options_relief.index(curr_p3) if curr_p3 in options_relief else 0,
                            key=f"ov_s3_{rig_name}_{position}"
                        )
                        new_t3 = r3_c2.text_input(
                            "Time",
                            value=curr_t3,
                            placeholder="Auto",
                            help="Leave as 'Auto' to detect time from OT/Leave/Trade automatically, or type 4-digit time (e.g. 0400).",
                            key=f"ov_t3_{rig_name}_{position}"
                        )

                        with st.expander("➕ 4th Person (Optional)", expanded=(curr_p4 != "-- None --")):
                            r4_c1, r4_c2 = st.columns([2.3, 1])
                            new_p4 = r4_c1.selectbox(
                                "4th Person (Relief 3)",
                                options_relief,
                                index=options_relief.index(curr_p4) if curr_p4 in options_relief else 0,
                                key=f"ov_s4_{rig_name}_{position}"
                            )
                            new_t4 = r4_c2.text_input(
                                "Time",
                                value=curr_t4,
                                placeholder="Auto",
                                key=f"ov_t4_{rig_name}_{position}"
                            )

                        btn_s1, btn_s2 = st.columns([1.4, 1])
                        save_clicked = btn_s1.button("💾 Save", key=f"btn_{rig_name}_{position}", type="primary", use_container_width=True)
                        reset_clicked = btn_s2.button("🔄 Auto", key=f"rst_{rig_name}_{position}", use_container_width=True, help="Unlock this seat and return to Auto")

                        if reset_clicked:
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s", (target_date_str, seat_name))
                                log_audit_event(c, "Seat Lock Removed", target_date_str, f"Reset {seat_name} to Auto")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

                        if save_clicked:
                            collected_slots = [(new_p1, "0700")]
                            for cand_p, cand_t in [(new_p2, new_t2), (new_p3, new_t3), (new_p4, new_t4)]:
                                if cand_p != "-- None --":
                                    collected_slots.append((cand_p, normalize_time_token(cand_t)))

                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s", (target_date_str, seat_name))

                                # Clear any single FULL lock on another seat in the same rig group for newly locked personnel
                                t_rig = seat_name.split(" | ")[0].strip()
                                for sl_name, _ in collected_slots:
                                    if sl_name in ("-- Auto --", "VACANT"):
                                        continue
                                    c.execute("SELECT id, Seat, Period FROM Manual_Overrides WHERE Target_Date = %s AND Name = %s", (target_date_str, sl_name))
                                    for ex_id, ex_seat, ex_per in c.fetchall():
                                        if str(ex_seat).startswith("ADMIN_CREW"):
                                            continue
                                        ex_rig = str(ex_seat).split(" | ")[0].strip()
                                        same_group = (
                                            (t_rig in PRIMARY_RIGS and ex_rig in PRIMARY_RIGS)
                                            or (t_rig == "Tanker" and ex_rig == "Tanker")
                                            or (t_rig not in PRIMARY_RIGS and t_rig != "Tanker" and ex_rig not in PRIMARY_RIGS and ex_rig != "Tanker")
                                        )
                                        if same_group and str(ex_per or "FULL").upper() == "FULL":
                                            c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ex_id,))

                                if len(collected_slots) == 1:
                                    only_p = collected_slots[0][0]
                                    if only_p != "-- Auto --":
                                        c.execute(
                                            "INSERT INTO Manual_Overrides (Target_Date, Name, Seat, Period) VALUES (%s, %s, %s, 'FULL')",
                                            (target_date_str, only_p, seat_name)
                                        )
                                    audit_desc = f"{seat_name} set to {only_p}"
                                else:
                                    seg_inserts = []
                                    desc_parts = []
                                    for idx_sl, (sl_name, sl_time) in enumerate(collected_slots):
                                        per_code = f"SEG:{idx_sl + 1}:{sl_time}"
                                        seg_inserts.append((target_date_str, sl_name, seat_name, per_code))
                                        if idx_sl == 0:
                                            desc_parts.append(sl_name)
                                        else:
                                            t_lbl = "Auto" if sl_time == "AUTO" else sl_time
                                            desc_parts.append(f"{sl_name} ({t_lbl})")
                                    c.executemany(
                                        "INSERT INTO Manual_Overrides (Target_Date, Name, Seat, Period) VALUES (%s, %s, %s, %s)",
                                        seg_inserts
                                    )
                                    audit_desc = f"{seat_name} set to: " + " >> ".join(desc_parts)

                                log_audit_event(c, "Seat Lock Updated", target_date_str, audit_desc)
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()
                else:
                    st.markdown(disp_text)

            if rig_name == "ARO" and can_edit_roster:
                st.markdown("<hr style='margin: 0.5em 0;'>", unsafe_allow_html=True)
                with st.popover("🎲 Draw Watches", use_container_width=True):
                    with st.form(f"aro_draw_form_{target_date_str}"):
                        st.write("**Assign Watches:**")
                        watch_options = ["--"] + eligible_aro_names

                        def get_idx(val):
                            return watch_options.index(val) if val in watch_options else 0

                        w1 = st.selectbox("1200-1700", watch_options, index=get_idx(db_watches.get("1200-1700")))
                        w2 = st.selectbox("1700-2200", watch_options, index=get_idx(db_watches.get("1700-2200")))
                        w3 = st.selectbox("2200-0600", watch_options, index=get_idx(db_watches.get("2200-0600")))
                        w4 = st.selectbox("0600-0700", watch_options, index=get_idx(db_watches.get("0600-0700")))
                        if st.form_submit_button("Save Watches"):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM ARO_Watch WHERE Target_Date = %s", (target_date_str,))
                                inserts = [
                                    (target_date_str, "1200-1700", w1),
                                    (target_date_str, "1700-2200", w2),
                                    (target_date_str, "2200-0600", w3),
                                    (target_date_str, "0600-0700", w4)
                                ]
                                inserts = [w for w in inserts if w[2] != "--"]
                                if inserts:
                                    c.executemany("INSERT INTO ARO_Watch (Target_Date, Watch_Period, Name) VALUES (%s, %s, %s)", inserts)
                                watch_desc = ", ".join([f"{w[1]}: {w[2]}" for w in inserts]) if inserts else "Cleared all watches"
                                log_audit_event(c, "ARO Watches Updated", target_date_str, watch_desc)
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

    with rig_col1:
        display_rig("CH-222", "error")
        display_rig("R-221", "info")
        display_rig("Tanker", "info")
    with rig_col2:
        display_rig("E-221", "success")
        display_rig("ARO", "error")
    with rig_col3:
        display_rig("Crash-1", "warning")
        display_rig("Crash-3", "warning")
        display_rig("Crash-4", "warning")
        display_rig("Crash-8", "warning")
        for tr in temp_rigs:
            display_rig(tr, "info")

    st.divider()
    day_of_week = target_date.strftime("%A")

    # --- DIRECTLY UNDER TRUCK ASSIGNMENTS: STATION DETAILS (LEFT) & SHIFT NOTES / EVENTS (RIGHT) ---
    det_col, notes_col = st.columns([1.15, 1])

    with det_col:
        with st.container(border=True):
            st.subheader(f"🧹 Station Details ({day_of_week})")
            st.markdown(f"<ul style='margin-top: 0px;'>{station_details_html}</ul>", unsafe_allow_html=True)

            if is_admin:
                if not extra_details_df.empty:
                    st.caption("**Active Extra Details on This Date:**")
                    for _, exd in extra_details_df.iterrows():
                        ex_c1, ex_c2 = st.columns([5, 1])
                        ex_c1.markdown(f"➕ **{exd['task']}** *({exd['assigned_to']})*")
                        if ex_c2.button("🗑️", key=f"del_ex_det_{exd['id']}", use_container_width=True):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Extra_Station_Details WHERE id = %s", (exd['id'],))
                                log_audit_event(c, "Extra Detail Removed", target_date_str, f"Removed extra detail: {exd['task']}")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

                with st.expander("➕ Add Extra Station Detail for This Date"):
                    with st.form(f"add_extra_detail_form_{target_date_str}", clear_on_submit=True):
                        ex_task = st.text_input("Extra Detail / Task Description", placeholder="e.g., Wash bay floors, hose testing, inventory check...")
                        assign_choices = [
                            "All On-Duty Crew", "E-221 Crew", "R-221 Crew",
                            "Rescue Driver", "Rescue Backseat", "Engine Driver", "Engine Backseat", "ARO"
                        ] + on_duty_dropdown_list
                        ex_assign = st.selectbox("Assigned To", assign_choices)
                        ex_custom_assign = st.text_input("OR Custom Assignment (Optional)", placeholder="Leave blank to use dropdown above")
                        if st.form_submit_button("Add Extra Detail", type="primary", use_container_width=True):
                            if not ex_task.strip():
                                st.error("Please enter a task description.")
                            else:
                                final_assign = ex_custom_assign.strip() if ex_custom_assign.strip() else ex_assign
                                conn = get_db_connection()
                                try:
                                    c = conn.cursor()
                                    c.execute(
                                        "INSERT INTO Extra_Station_Details (Target_Date, Task, Assigned_To, Created_By) VALUES (%s, %s, %s, %s)",
                                        (target_date_str, ex_task.strip(), final_assign, current_admin_name)
                                    )
                                    log_audit_event(c, "Extra Detail Added", target_date_str, f"Added extra station detail: '{ex_task.strip()}' ({final_assign})")
                                    conn.commit()
                                finally:
                                    conn.close()
                                st.success("Extra station detail added!")
                                time.sleep(0.5)
                                st.rerun()

        with st.container(border=True):
            st.subheader(f"📆 Events & Training ({target_date_str})")
            st.markdown(f"<ul style='margin-top: 0px;'>{events_html}</ul>", unsafe_allow_html=True)

    with notes_col:
        with st.container(border=True):
            st.subheader("📌 Daily Shift Notes / Pass-On")
            if can_edit_roster:
                with st.form(f"daily_notes_form_{target_date_str}"):
                    note_input = st.text_area(
                        "Shift Notes (printed neatly on the Daily Roster)",
                        value=current_daily_note,
                        height=155,
                        placeholder="Type any shift announcements, pass-on notes, hydrant/airfield notices, or special instructions for this date...",
                        label_visibility="collapsed"
                    )
                    if current_daily_note and current_note_author:
                        st.caption(f"Last updated by **{current_note_author}** at {current_note_time}")
                    nc_btn1, nc_btn2 = st.columns([3, 1])
                    save_note_btn = nc_btn1.form_submit_button("💾 Save Shift Notes", type="primary", use_container_width=True)
                    clear_note_btn = nc_btn2.form_submit_button("🗑️ Clear", use_container_width=True)

                    if save_note_btn:
                        cleaned_note = note_input.strip()
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            now_ts = get_station_timestamp_str()
                            if cleaned_note:
                                c.execute(
                                    """INSERT INTO Daily_Notes (Target_Date, Notes_Text, Updated_By, Updated_At)
                                       VALUES (%s, %s, %s, %s)
                                       ON CONFLICT (Target_Date) DO UPDATE SET
                                           Notes_Text = EXCLUDED.Notes_Text,
                                           Updated_By = EXCLUDED.Updated_By,
                                           Updated_At = EXCLUDED.Updated_At""",
                                    (target_date_str, cleaned_note, current_admin_name, now_ts)
                                )
                                log_audit_event(c, "Daily Notes Updated", target_date_str, f"Updated shift notes ({len(cleaned_note)} chars)")
                            else:
                                c.execute("DELETE FROM Daily_Notes WHERE Target_Date = %s", (target_date_str,))
                                log_audit_event(c, "Daily Notes Cleared", target_date_str, "Cleared shift notes")
                            conn.commit()
                        finally:
                            conn.close()
                        st.success("Shift notes saved!")
                        time.sleep(0.6)
                        st.rerun()

                    if clear_note_btn:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute("DELETE FROM Daily_Notes WHERE Target_Date = %s", (target_date_str,))
                            log_audit_event(c, "Daily Notes Cleared", target_date_str, "Cleared shift notes")
                            conn.commit()
                        finally:
                            conn.close()
                        st.success("Shift notes cleared!")
                        time.sleep(0.6)
                        st.rerun()
            else:
                if current_daily_note:
                    with st.container(border=True):
                        st.markdown(current_daily_note.replace("\n", "  \n"))
                        if current_note_author:
                            st.caption(f"Posted by **{current_note_author}** ({current_note_time})")
                else:
                    st.info("No shift notes posted for this date.")

    if can_edit_roster:
        st.divider()
        st.markdown("### 🛠️ Shift Adjustments & Seat Locks")
        if target_date < station_today:
            st.caption("ℹ️ **Historical Shift:** This date has already passed and is automatically committed to Seat Statistics. Any overrides or edits made here automatically update history.")
        elif target_date == station_today:
            st.caption("ℹ️ **Active Shift:** Today's roster will automatically commit to Seat Statistics when the date rolls over to tomorrow.")
        else:
            st.caption("ℹ️ **Dynamic Rolling Forecast:** Future shifts automatically account for projected seat hours from Today and all intermediate shifts.")

        rm_col1, rm_col2 = st.columns(2)

        if rm_col1.button("🔒 Lock Entire Current Roster", use_container_width=True):
            conn = get_db_connection()
            try:
                c = conn.cursor()
                # Preserve any ADMIN_CREW additions
                admin_crew_rows = []
                if not overrides_df.empty:
                    for _, ov_r in overrides_df.iterrows():
                        if str(ov_r['seat']).startswith("ADMIN_CREW"):
                            admin_crew_rows.append((target_date_str, ov_r['name'], ov_r['seat'], ov_r.get('period') or 'FULL'))

                c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s", (target_date_str,))
                inserts = list(admin_crew_rows)
                seen_am_primary = set()
                seen_pm_primary = set()
                for rig, seats in am_roster.items():
                    if rig not in PRIMARY_RIGS:
                        continue
                    for pos, am_name in seats.items():
                        seat_name = f"{rig} | {pos}"
                        if seat_name not in all_seats_list:
                            continue
                        existing_segs = seat_to_override_segments.get(seat_name, [])
                        if len(existing_segs) >= 2:
                            for idx_s, (_, seg_n, seg_t) in enumerate(existing_segs):
                                clean_sn = clean_display_name(seg_n) if seg_n not in ("-- Auto --", "VACANT") else seg_n
                                inserts.append((target_date_str, clean_sn, seat_name, f"SEG:{idx_s + 1}:{seg_t}"))
                            if existing_segs[0][1] not in ("-- Auto --", "VACANT"):
                                seen_am_primary.add(clean_display_name(existing_segs[0][1]))
                            if existing_segs[-1][1] not in ("-- Auto --", "VACANT"):
                                seen_pm_primary.add(clean_display_name(existing_segs[-1][1]))
                            continue

                        pm_name = pm_roster[rig][pos]
                        clean_am = clean_display_name(am_name) if am_name else ""
                        clean_pm = clean_display_name(pm_name) if pm_name else ""

                        if clean_am and clean_am == clean_pm:
                            if (clean_am not in seen_am_primary and clean_am not in seen_pm_primary) or clean_am == "VACANT":
                                inserts.append((target_date_str, clean_am, seat_name, "FULL"))
                                if clean_am != "VACANT":
                                    seen_am_primary.add(clean_am)
                                    seen_pm_primary.add(clean_am)
                        else:
                            if clean_am and (clean_am not in seen_am_primary or clean_am == "VACANT"):
                                inserts.append((target_date_str, clean_am, seat_name, "SEG:1:0700"))
                                if clean_am != "VACANT":
                                    seen_am_primary.add(clean_am)
                            if clean_pm and (clean_pm not in seen_pm_primary or clean_pm == "VACANT"):
                                inserts.append((target_date_str, clean_pm, seat_name, "SEG:2:AUTO"))
                                if clean_pm != "VACANT":
                                    seen_pm_primary.add(clean_pm)
                if inserts:
                    c.executemany("INSERT INTO Manual_Overrides (Target_Date, Name, Seat, Period) VALUES (%s, %s, %s, %s)", inserts)
                log_audit_event(c, "Roster Locked", target_date_str, f"Locked entire current roster ({len(inserts)} seat locks applied)")
                conn.commit()
            finally:
                conn.close()
            st.success("Roster successfully locked!")
            time.sleep(0.4)
            st.rerun()

        if rm_col2.button("🔓 Unlock All Seats on This Date", use_container_width=True):
            conn = get_db_connection()
            try:
                c = conn.cursor()
                c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s", (target_date_str,))
                log_audit_event(c, "Roster Unlocked", target_date_str, "Unlocked all seats for this date")
                conn.commit()
            finally:
                conn.close()
            st.success("All manual seat locks cleared for this date!")
            time.sleep(0.4)
            st.rerun()

        if is_admin:
            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown("##### ⚠️ Seat Eligibility & Restrictions")
            st.caption("Select any firefighter to customize which seat assignments they are eligible for (including ARO, Officer seats, Structural Drivers, Backseats, Crash Trucks, and Tanker). **Checked = Eligible, Unchecked = Ineligible.**")

            @_ui_fragment
            def _render_seat_eligibility_selector():
                rest_candidates = on_duty_dropdown_list + [n for n in all_names if n not in on_duty_dropdown_list]
                r_person = st.selectbox("Select Firefighter", rest_candidates, key="rest_p_sel")
                curr_p_blocked = get_person_blocked_seats(r_person)
                curr_p_note = str(personnel_info.get(r_person, {}).get('Restriction_Note', '') or '').strip()

                with st.form(f"quick_seat_restriction_form_{r_person}", clear_on_submit=False):
                    new_blocked_set = render_seat_eligibility_checkboxes(f"qr_elig_{r_person}", curr_p_blocked)
                    r_note = st.text_input(
                        "Reason / Supervisor Note (Optional)",
                        value=curr_p_note,
                        placeholder="e.g., New hire — backseat only until signed off, or remedial driver training",
                        key=f"rest_note_in_{r_person}"
                    )
                    if st.form_submit_button("💾 Save Seat Eligibility", type="primary", use_container_width=True):
                        encoded_rest = encode_blocked_seats(new_blocked_set)
                        summary_rest = format_restriction_summary(encoded_rest)
                        clean_note = r_note.strip() if encoded_rest != "None" else ""
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            r_p_rows = all_personnel_df[all_personnel_df['name'] == r_person]
                            if not r_p_rows.empty and 'id' in r_p_rows.columns:
                                c.execute(
                                    "UPDATE Personnel SET Seat_Restriction = %s, Restriction_Note = %s WHERE id = %s",
                                    (encoded_rest, clean_note, int(r_p_rows.iloc[0]['id']))
                                )
                            else:
                                c.execute(
                                    "UPDATE Personnel SET Seat_Restriction = %s, Restriction_Note = %s WHERE Name = %s",
                                    (encoded_rest, clean_note, r_person)
                                )
                            action_lbl = "Seat Restriction Cleared" if encoded_rest == "None" else "Seat Eligibility Updated"
                            log_audit_event(
                                c,
                                action_lbl,
                                target_date_str,
                                f"{r_person}: {summary_rest}" + (f" (Note: {clean_note})" if clean_note else "")
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"Updated seat eligibility for {r_person}!")
                        time.sleep(0.5)
                        trigger_full_rerun()

            rest_col1, rest_col2 = st.columns([1.2, 1])
            with rest_col1:
                _render_seat_eligibility_selector()

            with rest_col2:
                restricted_df = all_personnel_df[all_personnel_df['seat_restriction'].apply(lambda v: len(parse_blocked_seats(v)) > 0)].sort_values(by=['shift', 'seniority'])
                if restricted_df.empty:
                    st.info("No personnel currently have active seat restrictions — everyone is eligible for all seats.")
                else:
                    for _, rp in restricted_df.iterrows():
                        with st.container(border=True):
                            rc1, rc2 = st.columns([4, 1.35])
                            on_duty_tag = " 🟢 *(On-Duty Today)*" if rp['name'] in on_duty_dropdown_list else f" *({rp['shift']}-Shift)*"
                            note_line = f"  \n📝 *{rp['restriction_note']}*" if str(rp.get('restriction_note', '') or '').strip() else ""
                            rest_disp = format_restriction_summary(rp['seat_restriction'])
                            rc1.markdown(
                                f"⚠️ **{rp['name']}**{on_duty_tag}  \n"
                                f"`{rest_disp}`{note_line}"
                            )
                            if rc2.button("✅ All Eligible", key=f"clr_rest_{rp.get('id', rp['name'])}", use_container_width=True, help="Check all seats and restore to normal rotation"):
                                conn = get_db_connection()
                                try:
                                    c = conn.cursor()
                                    if 'id' in rp and pd.notna(rp['id']):
                                        c.execute(
                                            "UPDATE Personnel SET Seat_Restriction = 'None', Restriction_Note = '' WHERE id = %s",
                                            (int(rp['id']),)
                                        )
                                    else:
                                        c.execute(
                                            "UPDATE Personnel SET Seat_Restriction = 'None', Restriction_Note = '' WHERE Name = %s",
                                            (rp['name'],)
                                        )
                                    log_audit_event(c, "Seat Restriction Cleared", target_date_str, f"Restored {rp['name']} to all seats eligible")
                                    conn.commit()
                                finally:
                                    conn.close()
                                st.rerun()


        st.divider()
        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("##### 🔧 Quick Manual Overrides & Admin Crew Addition (Garver / McNamara)")
        st.caption("Lock any personnel (including Capt. Garver & AC McNamara even when manning is ≥ 9) into a specific seat, or select **➕ Add to Active Shift Crew (Auto-Assign Seat)** to add Garver or McNamara to the shift rotation.")
        ov_col1, ov_col2 = st.columns([1, 1])
        with ov_col1:
            with st.form("override_form", clear_on_submit=True):
                o_name = st.selectbox("Personnel", ["VACANT"] + on_duty_dropdown_list, key="ov_n")
                seat_override_options = ["➕ Add to Active Shift Crew (Auto-Assign Seat)"] + all_seats_list
                o_seat = st.selectbox("Assign to Seat (or Auto-Assign)", seat_override_options, index=1, key="ov_s")
                period_labels = {
                    "FULL": "Full Shift (0700-0700)",
                    "AM": "1st Coverage (0700 Start)",
                    "PM": "Relief Coverage (Auto Time)"
                }
                o_period = st.selectbox(
                    "Shift Portion",
                    options=["FULL", "AM", "PM"],
                    format_func=lambda x: period_labels[x],
                    key="ov_p"
                )

                if st.form_submit_button("Save Override / Add to Crew", type="primary"):
                    if o_seat == "➕ Add to Active Shift Crew (Auto-Assign Seat)" and o_name == "VACANT":
                        st.error("Please select a person to add to the active shift crew.")
                    else:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            if o_seat == "➕ Add to Active Shift Crew (Auto-Assign Seat)":
                                admin_crew_seat = f"ADMIN_CREW | {o_name}"
                                c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s", (target_date_str, admin_crew_seat))
                                c.execute(
                                    "INSERT INTO Manual_Overrides (Target_Date, Name, Seat, Period) VALUES (%s, %s, %s, %s)",
                                    (target_date_str, o_name, admin_crew_seat, o_period)
                                )
                                log_audit_event(c, "Admin Added to Crew", target_date_str, f"Manually added {o_name} to active shift crew ({period_labels[o_period]})")
                            else:
                                if o_period == "FULL":
                                    c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s", (target_date_str, o_seat))
                                elif o_period == "AM":
                                    c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s AND Period = 'AM'", (target_date_str, o_seat))
                                    c.execute("UPDATE Manual_Overrides SET Period = 'PM' WHERE Target_Date = %s AND Seat = %s AND (Period = 'FULL' OR Period IS NULL)", (target_date_str, o_seat))
                                elif o_period == "PM":
                                    c.execute("DELETE FROM Manual_Overrides WHERE Target_Date = %s AND Seat = %s AND Period = 'PM'", (target_date_str, o_seat))
                                    c.execute("UPDATE Manual_Overrides SET Period = 'AM' WHERE Target_Date = %s AND Seat = %s AND (Period = 'FULL' OR Period IS NULL)", (target_date_str, o_seat))

                                if o_name != "VACANT":
                                    t_rig = o_seat.split(" | ")[0].strip()
                                    c.execute("SELECT id, Seat, Period FROM Manual_Overrides WHERE Target_Date = %s AND Name = %s", (target_date_str, o_name))
                                    for ex_id, ex_seat, ex_per in c.fetchall():
                                        if str(ex_seat).startswith("ADMIN_CREW"):
                                            continue
                                        ex_rig = str(ex_seat).split(" | ")[0].strip()
                                        same_group = (
                                            (t_rig in PRIMARY_RIGS and ex_rig in PRIMARY_RIGS)
                                            or (t_rig == "Tanker" and ex_rig == "Tanker")
                                            or (t_rig not in PRIMARY_RIGS and t_rig != "Tanker" and ex_rig not in PRIMARY_RIGS and ex_rig != "Tanker")
                                        )
                                        if not same_group:
                                            continue
                                        ex_p = str(ex_per or "FULL").upper()
                                        if o_period == "FULL":
                                            c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ex_id,))
                                        elif o_period == "AM":
                                            if ex_p == "AM":
                                                c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ex_id,))
                                            elif ex_p == "FULL":
                                                c.execute("UPDATE Manual_Overrides SET Period = 'PM' WHERE id = %s", (ex_id,))
                                        elif o_period == "PM":
                                            if ex_p == "PM":
                                                c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ex_id,))
                                            elif ex_p == "FULL":
                                                c.execute("UPDATE Manual_Overrides SET Period = 'AM' WHERE id = %s", (ex_id,))

                                c.execute(
                                    "INSERT INTO Manual_Overrides (Target_Date, Name, Seat, Period) VALUES (%s, %s, %s, %s)",
                                    (target_date_str, o_name, o_seat, o_period)
                                )
                                log_audit_event(c, "Seat Lock Added", target_date_str, f"Locked {o_name} into {o_seat} ({period_labels[o_period]})")
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"Saved override for {o_name} ({period_labels[o_period]}).")
                        time.sleep(0.4)
                        st.rerun()

        with ov_col2:
            if overrides_df.empty:
                st.info("No active overrides for this date.")
            else:
                for _, ov in overrides_df.iterrows():
                    with st.container(border=True):
                        cols = st.columns([4, 1])
                        per_badge = format_override_period_badge(ov.get('period') or 'FULL')
                        seat_disp = "Added to Active Shift Crew (Auto-Seat)" if str(ov['seat']).startswith("ADMIN_CREW") else ov['seat']
                        cols[0].markdown(f"**{ov['name']}** ➡️ {seat_disp} &nbsp; `[{per_badge}]`")
                        if cols[1].button("🗑", key=f"del_ov_{ov['id']}", use_container_width=True):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Manual_Overrides WHERE id = %s", (ov['id'],))
                                log_audit_event(c, "Seat Lock Removed", target_date_str, f"Removed lock: {ov['name']} -> {seat_disp} ({per_badge})")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()


# ==========================================
# PAGE 2: OVERTIME ROSTER
# ==========================================
elif selected_page == "⏱️ Overtime Roster":
    st.subheader("⏱️ Overtime Roster Management")

    _ot_b_cached, _ot_arch_cached = load_ot_buckets_and_archives_cached()
    df_ot = _ot_b_cached.copy()

    df_ot.columns = [c.capitalize() for c in df_ot.columns]
    df_ot = df_ot.sort_values(by=['Contact', 'Current_hours', 'Seniority'], ascending=[True, True, True]).reset_index(drop=True)

    grid_height = (len(df_ot) * 35) + 40

    if not is_admin:
        if can_edit_roster:
            st.markdown("*(Read-Only View — `Roster Editor` access is limited to Daily Roster positions and shift notes.)*")
        else:
            st.markdown("*(Read-Only View. Enter Officer/Admin PIN to process callouts.)*")
        st.dataframe(df_ot[['Seniority', 'Name', 'Shift', 'Current_hours', 'Contact']], use_container_width=True, hide_index=True, height=grid_height)
    else:
        st.markdown("### Process New Callout")
        st.markdown("Use the grid below to check the boxes for personnel who were charged or awarded. The system will automatically catch typos and prevent double-dipping.")

        df_ot['Charged'] = False
        df_ot['Awarded'] = False

        edited_df = st.data_editor(
            df_ot,
            column_config={
                "Charged": st.column_config.CheckboxColumn("Charged"),
                "Awarded": st.column_config.CheckboxColumn("Awarded"),
            },
            disabled=["Seniority", "Name", "Shift", "Current_hours", "Contact"],
            use_container_width=True,
            hide_index=True,
            height=grid_height
        )

        st.markdown("##### Callout Details")
        ot_c1, ot_c2, ot_c3, ot_c4, ot_c5 = st.columns([1.5, 1.5, 1, 1, 1])
        with ot_c1:
            callout_hours = st.number_input("Callout Hours", value=24.0, min_value=0.5, max_value=48.0, step=0.5)
        with ot_c2:
            ot_worked_date = st.date_input("Date to be Worked", value=target_date)
        with ot_c3:
            ot_shift = st.selectbox("Shift", ["A", "B", "C"])
        with ot_c4:
            ot_start = st.text_input("Start Time", "0700", key="ot_t_s")
        with ot_c5:
            ot_end = st.text_input("End Time", "0700", key="ot_t_e")

        auto_log_ot = st.checkbox("Automatically add Awarded personnel to Daily Overtime Log", value=True)
        ot_notes = st.text_input("Callout Notes (Required)", placeholder="e.g., Shift coverage for vacancy...")

        if st.button("Process & Commit Hours", type="primary"):
            both_checked = edited_df[edited_df['Charged'] & edited_df['Awarded']]['Name'].tolist()
            if not ot_notes.strip():
                st.error("Notes cannot be blank to process a callout.")
            elif both_checked:
                st.error(f"Cannot mark the same person as both Charged and Awarded: {', '.join(both_checked)}")
            else:
                archive_stamp = f"{datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')}"
                compiled_notes = f"[{ot_worked_date.strftime('%Y-%m-%d')} | {ot_shift}-Shift | {ot_start}-{ot_end} | By: {current_admin_name}] {ot_notes}"
                archive_records = []

                df_print = edited_df[edited_df['Contact'] == 'Yes'].copy()
                for _, r in df_print.iterrows():
                    is_awarded = bool(r['Awarded'])
                    is_charged = bool(r['Charged'])

                    hours_applied = callout_hours if (is_awarded or is_charged) else 0.0

                    if is_awarded:
                        status = "🟢 Awarded"
                    elif is_charged:
                        status = "🟡 Charged"
                    else:
                        status = "⚪ Skipped / Working"

                    archive_records.append((archive_stamp, compiled_notes, r['Name'], r['Current_hours'], hours_applied, status))

                updates = []
                ot_log_inserts = []
                worked_date_str = ot_worked_date.strftime("%Y-%m-%d")

                for _, r in edited_df.iterrows():
                    is_awarded = bool(r['Awarded'])
                    is_charged = bool(r['Charged'])

                    hours_applied = callout_hours if (is_awarded or is_charged) else 0.0

                    if hours_applied > 0:
                        new_hours = r['Current_hours'] + hours_applied
                        updates.append((new_hours, r['Name']))

                    if is_awarded and auto_log_ot:
                        ot_log_inserts.append((worked_date_str, r['Name'], "Voluntary", ot_start, ot_end, float(callout_hours)))

                conn = get_db_connection()
                try:
                    c = conn.cursor()
                    if archive_records:
                        c.executemany(
                            "INSERT INTO OT_Archive (Archive_Stamp, Notes, Name, Start_Hours, Hours_Applied, Status) VALUES (%s, %s, %s, %s, %s, %s)",
                            archive_records
                        )
                    if updates:
                        c.executemany("UPDATE Overtime_Buckets SET Current_Hours = %s WHERE Name = %s", updates)
                    skipped_dup_ot = []
                    if ot_log_inserts:
                        filtered_ot_inserts = []
                        for ins_dt, ins_nm, ins_tp, ins_st, ins_et, ins_hr in ot_log_inserts:
                            if find_overlapping_entries(c, "Overtime_Log", ins_dt, ins_nm, ins_st, ins_et, ins_hr):
                                skipped_dup_ot.append(ins_nm)
                            else:
                                filtered_ot_inserts.append((ins_dt, ins_nm, ins_tp, ins_st, ins_et, ins_hr))
                        if filtered_ot_inserts:
                            c.executemany(
                                "INSERT INTO Overtime_Log (Target_Date, Name, OT_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                filtered_ot_inserts
                            )
                    awarded_list = edited_df[edited_df['Awarded']]['Name'].tolist()
                    charged_list = edited_df[edited_df['Charged']]['Name'].tolist()
                    mark_past_dates_for_resync(c, [worked_date_str])
                    log_audit_event(
                        c,
                        "OT Callout Processed",
                        worked_date_str,
                        f"{callout_hours}h ({ot_shift}-Shift {ot_start}-{ot_end}) | Awarded: {', '.join(awarded_list) or 'None'} | Charged: {', '.join(charged_list) or 'None'} | Notes: {ot_notes}"
                    )
                    conn.commit()
                finally:
                    conn.close()
                if skipped_dup_ot:
                    st.warning(f"⚠️ Skipped adding {', '.join(skipped_dup_ot)} to the Daily Overtime Log (overlapping OT already logged on {worked_date_str}).")
                st.success(f"Callout successfully processed! Snapshot saved as {archive_stamp}.")
                time.sleep(1.5 if skipped_dup_ot else 0.4)
                st.rerun()

    # --- ARCHIVES OUTSIDE ADMIN LOOP (PUBLIC VISIBILITY) ---
    st.divider()
    st.subheader("🗄️ Callout Archives")
    archive_df = _ot_arch_cached.copy()

    if not archive_df.empty:
        archive_df.columns = [c.lower() for c in archive_df.columns]
        archive_df['new_hours'] = archive_df['start_hours'] + archive_df['hours_applied']

        archive_groups = archive_df['archive_stamp'].unique()
        for stamp in archive_groups[:10]:
            stamp_df = archive_df[archive_df['archive_stamp'] == stamp]
            stamp_notes = stamp_df['notes'].iloc[0]
            archive_height = (len(stamp_df) * 35) + 40

            with st.expander(f"Snapshot: {stamp} | Notes: {stamp_notes}"):
                c1, c2 = st.columns(2)
                left_df = stamp_df[['name', 'start_hours', 'hours_applied', 'status']].copy()
                left_df.rename(columns={'name': 'Name', 'start_hours': 'Old Hours', 'hours_applied': 'Hours', 'status': 'Action'}, inplace=True)
                left_df = left_df.sort_values(by='Old Hours', ascending=True).reset_index(drop=True)

                def color_rows(row):
                    if 'Awarded' in str(row['Action']):
                        return ['background-color: #c8e6c9; color: black'] * len(row)
                    if 'Charged' in str(row['Action']):
                        return ['background-color: #fff9c4; color: black'] * len(row)
                    return [''] * len(row)

                styled_left = left_df.style.apply(color_rows, axis=1)

                with c1:
                    st.markdown("**Canvass Roster (Before)**")
                    st.dataframe(styled_left, use_container_width=True, hide_index=True, height=archive_height)

                right_df = stamp_df[['name', 'new_hours']].copy()
                right_df.rename(columns={'name': 'Name', 'new_hours': 'New Hours'}, inplace=True)
                right_df = right_df.sort_values(by='New Hours', ascending=True).reset_index(drop=True)

                with c2:
                    st.markdown("**Updated List (After)**")
                    st.dataframe(right_df, use_container_width=True, hide_index=True, height=archive_height)

# ==========================================
# PAGE 3: LEAVE CALENDAR
# ==========================================
elif selected_page == "📅 Leave Calendar":
    cal_col1, cal_col2, _ = st.columns([1, 1, 4])
    with cal_col1:
        selected_month = st.selectbox("Month", range(1, 13), index=target_date.month - 1, format_func=lambda x: calendar.month_name[x])
    with cal_col2:
        selected_year = st.selectbox("Year", dynamic_years, index=dynamic_years.index(target_date.year))

    if is_admin:
        with st.expander("➕ Quick Add on Calendar: Leave, Overtime, or Shift Trade", expanded=False):
            q_col1, q_col2, q_col3 = st.columns(3)

            with q_col1:
                st.markdown("##### 🏖️ Enter Leave")
                with st.form("cal_leave_form", clear_on_submit=True):
                    cl_date_range = st.date_input("Target Date(s)", value=(target_date, target_date), key="cal_l_dt")
                    cl_name = st.selectbox("Personnel", all_names, key="cal_l_name")
                    cl_types = sorted([
                        "Annual Leave", "Sick Leave", "Paternity Leave", "Union Leave", "Bereavement Leave",
                        "Medical Leave", "Military Leave", "Jury Duty", "NFPA Physical",
                        "Personal Leave", "Disability Leave", "Training"
                    ])
                    cl_type = st.selectbox("Leave Type", cl_types, key="cal_l_type")
                    cl_24h = st.checkbox("Full 24h Shift (0700-0700)", value=True, key="cal_l_24")
                    ct_c1, ct_c2 = st.columns(2)
                    cl_start = ct_c1.text_input("Start Time", "0700", key="cal_l_s")
                    cl_end = ct_c2.text_input("End Time", "0700", key="cal_l_e")

                    if st.form_submit_button("Save Leave", type="primary", use_container_width=True):
                        if isinstance(cl_date_range, (tuple, list)):
                            s_dt = cl_date_range[0]
                            e_dt = cl_date_range[1] if len(cl_date_range) > 1 else cl_date_range[0]
                        else:
                            s_dt = e_dt = cl_date_range

                        delta_d = e_dt - s_dt
                        dates_to_log = []
                        anchor = datetime.date(2026, 9, 16)
                        for i_d in range(delta_d.days + 1):
                            cur_dt = s_dt + datetime.timedelta(days=i_d)
                            cur_dt_str = cur_dt.strftime("%Y-%m-%d")
                            if not is_person_active_on_date(cl_name, cur_dt_str):
                                continue
                            p_sh, p_sc = get_effective_assignment_on_date(cl_name, cur_dt_str)
                            if p_sc == 'Admin':
                                if cur_dt.weekday() < 5:
                                    dates_to_log.append(cur_dt_str)
                            else:
                                s_mod = (cur_dt - anchor).days % 3
                                day_s = "A" if s_mod == 0 else ("B" if s_mod == 1 else "C")
                                if p_sh == day_s:
                                    dates_to_log.append(cur_dt_str)

                        if not dates_to_log:
                            st.error("No assigned shift days found in that range for this person.")
                        else:
                            if cl_24h:
                                cl_start, cl_end, cl_hours = "0700", "0700", 24.0
                            else:
                                cl_hours = calc_hours(cl_start, cl_end)
                            unlocked_all = []
                            conflict_msgs = []
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                for d in dates_to_log:
                                    ov_c = find_overlapping_entries(c, "Leave_Ledger", d, cl_name, cl_start, cl_end, cl_hours)
                                    if ov_c:
                                        conflict_msgs.append(f"{d}: {', '.join(ov_c)}")
                                if not conflict_msgs:
                                    inserts = [(d, cl_name, cl_type, cl_start, cl_end, cl_hours) for d in dates_to_log]
                                    c.executemany(
                                        "INSERT INTO Leave_Ledger (Target_Date, Name, Leave_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                        inserts
                                    )
                                    for d in dates_to_log:
                                        u_seats, _ = unlock_seats_for_leave(c, d, cl_name, cl_start, cl_end, cl_hours)
                                        unlocked_all.extend(u_seats)
                                    date_span_str = f"{dates_to_log[0]} to {dates_to_log[-1]}" if len(dates_to_log) > 1 else dates_to_log[0]
                                    mark_past_dates_for_resync(c, dates_to_log)
                                    log_audit_event(c, "Leave Logged", date_span_str, f"Logged {cl_type} for {cl_name} via Calendar: {len(dates_to_log)} shift(s) ({cl_start}-{cl_end}, {cl_hours}h/shift)")
                                    conn.commit()
                            finally:
                                conn.close()
                            if conflict_msgs:
                                st.error(f"⚠️ Duplicate / Overlapping Leave blocked for {cl_name} — already logged on: {'; '.join(conflict_msgs)}")
                            else:
                                unlock_msg = f" Auto-unlocked seat(s) to Auto: {', '.join(unlocked_all)}." if unlocked_all else ""
                                st.success(f"Logged {len(dates_to_log)} shift(s) of leave for {cl_name}.{unlock_msg}")
                                time.sleep(0.4)
                                st.rerun()

            with q_col2:
                st.markdown("##### 💰 Enter Overtime")
                with st.form("cal_ot_form", clear_on_submit=True):
                    co_date = st.date_input("Target Date", value=target_date, key="cal_o_dt")
                    co_name_dd = st.selectbox("Permanent Personnel", ["-- Select --"] + all_names, key="cal_o_dd")
                    co_name_wi = st.text_input("OR Write-In Name", placeholder="e.g., A1C Snuffy", key="cal_o_wi")
                    co_type = st.selectbox("OT Type", ["Voluntary", "Mandatory", "Guard Personnel On-Duty"], key="cal_o_type")
                    co_24h = st.checkbox("Full 24h Shift (0700-0700)", value=False, key="cal_o_24")
                    ot_c1, ot_c2 = st.columns(2)
                    co_start = ot_c1.text_input("Start Time", "1500", key="cal_o_s")
                    co_end = ot_c2.text_input("End Time", "0700", key="cal_o_e")

                    if st.form_submit_button("Save Overtime", type="primary", use_container_width=True):
                        final_o_name = co_name_wi.strip() if co_name_wi.strip() != "" else co_name_dd
                        if final_o_name == "-- Select --":
                            st.error("Please select a person or write one in!")
                        else:
                            if co_24h:
                                co_start, co_end, co_hours = "0700", "0700", 24.0
                            else:
                                co_hours = calc_hours(co_start, co_end)
                            co_dt_str = co_date.strftime("%Y-%m-%d")
                            ot_conflicts = []
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                ot_conflicts = find_overlapping_entries(c, "Overtime_Log", co_dt_str, final_o_name, co_start, co_end, co_hours)
                                if not ot_conflicts:
                                    c.execute(
                                        "INSERT INTO Overtime_Log (Target_Date, Name, OT_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                        (co_dt_str, final_o_name, co_type, co_start, co_end, co_hours)
                                    )
                                    mark_past_dates_for_resync(c, [co_dt_str])
                                    log_audit_event(c, "Overtime Logged", co_dt_str, f"Logged {co_type} for {final_o_name} via Calendar ({co_start}-{co_end}, {co_hours}h)")
                                    conn.commit()
                            finally:
                                conn.close()
                            if ot_conflicts:
                                st.error(f"⚠️ Duplicate / Overlapping Overtime blocked for {final_o_name} on {co_dt_str}: {', '.join(ot_conflicts)}")
                            else:
                                st.success(f"Logged OT for {final_o_name}.")
                                time.sleep(0.4)
                                st.rerun()

            with q_col3:
                st.markdown("##### 🔀 Enter Shift Trade")
                with st.form("cal_trade_form", clear_on_submit=True):
                    ct_name1 = st.selectbox("Person 1 (Name)", all_names, key="cal_t_n1")
                    ct_date1 = st.date_input("Person 1 Scheduled Date", value=target_date, key="cal_t_d1")
                    ct_name2 = st.selectbox("Person 2 (Name)", all_names, key="cal_t_n2")
                    ct_date2 = st.date_input("Person 2 Scheduled Date", value=target_date, key="cal_t_d2")
                    ct_24h = st.checkbox("Full 24h Trade (0700-0700)", value=True, key="cal_t_24")
                    tt_c1, tt_c2 = st.columns(2)
                    ct_start = tt_c1.text_input("Start Time", "0700", key="cal_t_s")
                    ct_end = tt_c2.text_input("End Time", "0700", key="cal_t_e")

                    if st.form_submit_button("Save Trade", type="primary", use_container_width=True):
                        if ct_name1 == ct_name2:
                            st.error("Personnel cannot trade with themselves!")
                        else:
                            if ct_24h:
                                ct_start, ct_end, ct_hours = "0700", "0700", 24.0
                            else:
                                ct_hours = calc_hours(ct_start, ct_end)
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute(
                                    "INSERT INTO Shift_Trades_V3 (Date_1, Name_1, Date_2, Name_2, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                    (ct_date1.strftime("%Y-%m-%d"), ct_name1, ct_date2.strftime("%Y-%m-%d"), ct_name2, ct_start, ct_end, ct_hours)
                                )
                                log_audit_event(
                                    c,
                                    "Shift Trade Logged",
                                    f"{ct_date1.strftime('%Y-%m-%d')} / {ct_date2.strftime('%Y-%m-%d')}",
                                    f"Trade via Calendar: {ct_name1} ({ct_date1.strftime('%Y-%m-%d')}) <-> {ct_name2} ({ct_date2.strftime('%Y-%m-%d')}) ({ct_start}-{ct_end}, {ct_hours}h)"
                                )
                                mark_past_dates_for_resync(c, [ct_date1.strftime("%Y-%m-%d"), ct_date2.strftime("%Y-%m-%d")])
                                conn.commit()
                            finally:
                                conn.close()
                            st.success(f"Logged Trade: {ct_name1} and {ct_name2}.")
                            time.sleep(0.4)
                            st.rerun()

    st.divider()
    cal_matrix = calendar.monthcalendar(selected_year, selected_month)
    days_of_week = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    header_cols = st.columns(7)
    for i, day_name in enumerate(days_of_week):
        header_cols[i].markdown(f"<h5 style='text-align: center;'>{day_name}</h5>", unsafe_allow_html=True)

    for week in cal_matrix:
        week_cols = st.columns(7)
        for i, day in enumerate(week):
            with week_cols[i]:
                if day != 0:
                    current_date = datetime.date(selected_year, selected_month, day)
                    date_str = current_date.strftime("%Y-%m-%d")
                    cal_shift_mod = (current_date - anchor_date).days % 3
                    if cal_shift_mod == 0:
                        shift_color, shift_name, day_shift = "#F44336", "A-Shift", "A"
                    elif cal_shift_mod == 1:
                        shift_color, shift_name, day_shift = "#2196F3", "B-Shift", "B"
                    else:
                        shift_color, shift_name, day_shift = "#4CAF50", "C-Shift", "C"

                    day_leave = all_leave_df[all_leave_df['target_date'] == date_str] if not all_leave_df.empty else pd.DataFrame()
                    day_ot = all_ot_df[all_ot_df['target_date'] == date_str] if not all_ot_df.empty else pd.DataFrame()

                    day_trades = []
                    if not all_trades_df.empty:
                        for _, t in all_trades_df.iterrows():
                            if t['date_1'] == date_str:
                                day_trades.append({
                                    'id': t['id'], 'Off_Name': t['name_1'], 'Work_Name': t['name_2'],
                                    'Start_Time': t['start_time'], 'End_Time': t['end_time'], 'Total_Hours': t['total_hours']
                                })
                            elif t['date_2'] == date_str:
                                day_trades.append({
                                    'id': t['id'], 'Off_Name': t['name_2'], 'Work_Name': t['name_1'],
                                    'Start_Time': t['start_time'], 'End_Time': t['end_time'], 'Total_Hours': t['total_hours']
                                })

                    day_hc = compute_date_skyline_headcount(current_date, include_admin_cap_at_9=True)
                    min_manning_day = min(day_hc) if day_hc else 0
                    am_manning_cal = day_hc[0] if day_hc else 0
                    pm_manning_cal = day_hc[80] if len(day_hc) > 80 else am_manning_cal

                    if min_manning_day < 9:
                        manning_color = "red"
                        if am_manning_cal != pm_manning_cal and min_manning_day in (am_manning_cal, pm_manning_cal):
                            cal_manning_disp = f"{am_manning_cal} ➔ {pm_manning_cal}"
                        elif min_manning_day < min(am_manning_cal, pm_manning_cal):
                            cal_manning_disp = f"{min_manning_day} (Low)"
                        else:
                            cal_manning_disp = str(min_manning_day)
                    else:
                        manning_color = "green"
                        cal_manning_disp = str(am_manning_cal) if am_manning_cal == pm_manning_cal else f"{am_manning_cal} ➔ {pm_manning_cal}"

                    day_transfers_eff = shift_transfers_df[shift_transfers_df['effective_date'] == date_str] if not shift_transfers_df.empty else pd.DataFrame()
                    day_new_starts = all_personnel_df[all_personnel_df['start_date'] == date_str] if not all_personnel_df.empty else pd.DataFrame()

                    with st.container(border=True):
                        st.markdown(
                            f"<div style='background-color:{shift_color}; color:white; padding: 6px 4px; border-radius: 4px; font-size: 1.25em; font-weight: 800; margin-bottom: 6px; text-align: center;'>{day} | {shift_name}</div>"
                            f"<div style='color:{manning_color}; font-size:1.0em; font-weight:bold; margin-bottom: 4px; text-align: center;'>Manning: {cal_manning_disp}</div>",
                            unsafe_allow_html=True
                        )
                        if not day_transfers_eff.empty:
                            for _, tr_c in day_transfers_eff.iterrows():
                                st.markdown(
                                    f"<div style='font-size:0.75em; background:#e3f2fd; color:#0d47a1; padding:2px 4px; border-radius:3px; margin-bottom:3px; text-align:center; font-weight:600;'>🔄 {tr_c['name']} ({tr_c['old_shift']}➔{tr_c['new_shift']})</div>",
                                    unsafe_allow_html=True
                                )
                        if not day_new_starts.empty:
                            for _, ns_c in day_new_starts.iterrows():
                                ns_sh, _ = get_effective_assignment_on_date(ns_c['name'], date_str)
                                st.markdown(
                                    f"<div style='font-size:0.75em; background:#e8f5e9; color:#1b5e20; padding:2px 4px; border-radius:3px; margin-bottom:3px; text-align:center; font-weight:600;'>🆕 {ns_c['name']} Starts ({ns_sh})</div>",
                                    unsafe_allow_html=True
                                )

                        cal_leave_type_opts = sorted([
                            "Annual Leave", "Sick Leave", "Paternity Leave", "Union Leave", "Bereavement Leave",
                            "Medical Leave", "Military Leave", "Jury Duty", "NFPA Physical",
                            "Personal Leave", "Disability Leave", "Training"
                        ])
                        cal_ot_type_opts = ["Voluntary", "Mandatory", "Guard Personnel On-Duty"]

                        if not day_leave.empty:
                            for _, l in day_leave.iterrows():
                                hrs = int(l['total_hours']) if l['total_hours'] % 1 == 0 else l['total_hours']
                                with st.popover(f"{get_icon(l['leave_type'])} {l['name']} ({hrs}h)", use_container_width=True):
                                    st.markdown(f"**{l['leave_type']}** ({l['start_time']} - {l['end_time']})")
                                    if is_admin:
                                        with st.form(f"edit_leave_cal_form_{l['id']}"):
                                            l_p_opts = all_names if l['name'] in all_names else [l['name']] + all_names
                                            ed_l_name = st.selectbox("Personnel", l_p_opts, index=l_p_opts.index(l['name']), key=f"ed_ln_{l['id']}")
                                            ed_l_dt = st.date_input("Date", value=current_date, key=f"ed_ld_{l['id']}")
                                            l_t_opts = cal_leave_type_opts if l['leave_type'] in cal_leave_type_opts else [l['leave_type']] + cal_leave_type_opts
                                            ed_l_type = st.selectbox("Leave Type", l_t_opts, index=l_t_opts.index(l['leave_type']), key=f"ed_lt_{l['id']}")
                                            ed_l_24 = st.checkbox("Full 24h (0700-0700)", value=(float(l['total_hours']) >= 24.0), key=f"ed_l24_{l['id']}")
                                            el_c1, el_c2 = st.columns(2)
                                            ed_l_s = el_c1.text_input("Start", value=str(l['start_time']), key=f"ed_ls_{l['id']}")
                                            ed_l_e = el_c2.text_input("End", value=str(l['end_time']), key=f"ed_le_{l['id']}")
                                            if st.form_submit_button("💾 Save Changes", type="primary", use_container_width=True):
                                                if ed_l_24:
                                                    new_s, new_e, new_h = "0700", "0700", 24.0
                                                else:
                                                    new_s, new_e = ed_l_s.strip(), ed_l_e.strip()
                                                    new_h = calc_hours(new_s, new_e)
                                                new_d_str = ed_l_dt.strftime("%Y-%m-%d")
                                                ed_l_conflicts = []
                                                conn = get_db_connection()
                                                try:
                                                    c = conn.cursor()
                                                    ed_l_conflicts = find_overlapping_entries(c, "Leave_Ledger", new_d_str, ed_l_name, new_s, new_e, new_h, exclude_id=l['id'])
                                                    if not ed_l_conflicts:
                                                        c.execute(
                                                            "UPDATE Leave_Ledger SET Target_Date=%s, Name=%s, Leave_Type=%s, Start_Time=%s, End_Time=%s, Total_Hours=%s WHERE id=%s",
                                                            (new_d_str, ed_l_name, ed_l_type, new_s, new_e, new_h, l['id'])
                                                        )
                                                        unlock_seats_for_leave(c, new_d_str, ed_l_name, new_s, new_e, new_h)
                                                        mark_past_dates_for_resync(c, [date_str, new_d_str])
                                                        log_audit_event(c, "Leave Edited", new_d_str, f"Edited leave for {ed_l_name}: {ed_l_type} ({new_s}-{new_e}, {new_h}h)")
                                                        conn.commit()
                                                finally:
                                                    conn.close()
                                                if ed_l_conflicts:
                                                    st.error(f"⚠️ Overlapping Leave exists for {ed_l_name} on {new_d_str}: {', '.join(ed_l_conflicts)}")
                                                else:
                                                    st.rerun()
                                        if st.button("🗑️ Cancel Leave", key=f"del_leave_{l['id']}", use_container_width=True):
                                            conn = get_db_connection()
                                            try:
                                                c = conn.cursor()
                                                c.execute("DELETE FROM Leave_Ledger WHERE id = %s", (l['id'],))
                                                mark_past_dates_for_resync(c, [date_str])
                                                log_audit_event(c, "Leave Cancelled", date_str, f"Cancelled {l['leave_type']} for {l['name']} ({l['start_time']}-{l['end_time']}, {hrs}h)")
                                                conn.commit()
                                            finally:
                                                conn.close()
                                            st.rerun()

                        if not day_leave.empty and (not day_ot.empty or day_trades):
                            st.markdown("<div style='padding: 12px 0px;'><div style='border-top: 3px dashed #888;'></div></div>", unsafe_allow_html=True)

                        if not day_ot.empty:
                            for _, o in day_ot.iterrows():
                                hrs = int(o['total_hours']) if o['total_hours'] % 1 == 0 else o['total_hours']
                                with st.popover(f"{get_icon(o['ot_type'])} {o['name']} ({hrs}h)", use_container_width=True):
                                    st.markdown(f"**{o['ot_type']}** ({o['start_time']} - {o['end_time']})")
                                    if is_admin:
                                        with st.form(f"edit_ot_cal_form_{o['id']}"):
                                            o_p_opts = all_names if o['name'] in all_names else [o['name']] + all_names
                                            ed_o_name = st.selectbox("Personnel", o_p_opts, index=o_p_opts.index(o['name']), key=f"ed_on_{o['id']}")
                                            ed_o_dt = st.date_input("Date", value=current_date, key=f"ed_od_{o['id']}")
                                            o_t_opts = cal_ot_type_opts if o['ot_type'] in cal_ot_type_opts else [o['ot_type']] + cal_ot_type_opts
                                            ed_o_type = st.selectbox("OT Type", o_t_opts, index=o_t_opts.index(o['ot_type']), key=f"ed_ot_{o['id']}")
                                            ed_o_24 = st.checkbox("Full 24h (0700-0700)", value=(float(o['total_hours']) >= 24.0), key=f"ed_o24_{o['id']}")
                                            eo_c1, eo_c2 = st.columns(2)
                                            ed_o_s = eo_c1.text_input("Start", value=str(o['start_time']), key=f"ed_os_{o['id']}")
                                            ed_o_e = eo_c2.text_input("End", value=str(o['end_time']), key=f"ed_oe_{o['id']}")
                                            if st.form_submit_button("💾 Save Changes", type="primary", use_container_width=True):
                                                if ed_o_24:
                                                    new_s, new_e, new_h = "0700", "0700", 24.0
                                                else:
                                                    new_s, new_e = ed_o_s.strip(), ed_o_e.strip()
                                                    new_h = calc_hours(new_s, new_e)
                                                new_d_str = ed_o_dt.strftime("%Y-%m-%d")
                                                ed_o_conflicts = []
                                                conn = get_db_connection()
                                                try:
                                                    c = conn.cursor()
                                                    ed_o_conflicts = find_overlapping_entries(c, "Overtime_Log", new_d_str, ed_o_name, new_s, new_e, new_h, exclude_id=o['id'])
                                                    if not ed_o_conflicts:
                                                        c.execute(
                                                            "UPDATE Overtime_Log SET Target_Date=%s, Name=%s, OT_Type=%s, Start_Time=%s, End_Time=%s, Total_Hours=%s WHERE id=%s",
                                                            (new_d_str, ed_o_name, ed_o_type, new_s, new_e, new_h, o['id'])
                                                        )
                                                        mark_past_dates_for_resync(c, [date_str, new_d_str])
                                                        log_audit_event(c, "Overtime Edited", new_d_str, f"Edited OT for {ed_o_name}: {ed_o_type} ({new_s}-{new_e}, {new_h}h)")
                                                        conn.commit()
                                                finally:
                                                    conn.close()
                                                if ed_o_conflicts:
                                                    st.error(f"⚠️ Overlapping OT exists for {ed_o_name} on {new_d_str}: {', '.join(ed_o_conflicts)}")
                                                else:
                                                    st.rerun()
                                        if st.button("🗑️ Cancel OT", key=f"del_ot_{o['id']}", use_container_width=True):
                                            conn = get_db_connection()
                                            try:
                                                c = conn.cursor()
                                                c.execute("DELETE FROM Overtime_Log WHERE id = %s", (o['id'],))
                                                mark_past_dates_for_resync(c, [date_str])
                                                log_audit_event(c, "Overtime Cancelled", date_str, f"Cancelled {o['ot_type']} OT for {o['name']} ({o['start_time']}-{o['end_time']}, {hrs}h)")
                                                conn.commit()
                                            finally:
                                                conn.close()
                                            st.rerun()

                        for t in day_trades:
                            hrs = int(t['Total_Hours']) if t['Total_Hours'] % 1 == 0 else t['Total_Hours']
                            time_str = f"{t['Start_Time']} - {t['End_Time']}" if hrs < 24 else "0700 - 0700"
                            with st.popover(f"🔀 {t['Off_Name']} 🔁 {t['Work_Name']} ({hrs}h)", use_container_width=True):
                                st.markdown(f"**Shift Trade** ({time_str})")
                                if is_admin:
                                    orig_trade_rows = all_trades_df[all_trades_df['id'] == t['id']]
                                    if not orig_trade_rows.empty:
                                        tr_row = orig_trade_rows.iloc[0]
                                        try:
                                            tr_d1 = datetime.datetime.strptime(str(tr_row['date_1']), "%Y-%m-%d").date()
                                        except Exception:
                                            tr_d1 = current_date
                                        try:
                                            tr_d2 = datetime.datetime.strptime(str(tr_row['date_2']), "%Y-%m-%d").date()
                                        except Exception:
                                            tr_d2 = current_date
                                        with st.form(f"edit_trade_cal_form_{t['id']}_{date_str}"):
                                            t_p1_opts = all_names if tr_row['name_1'] in all_names else [tr_row['name_1']] + all_names
                                            t_p2_opts = all_names if tr_row['name_2'] in all_names else [tr_row['name_2']] + all_names
                                            ed_t_n1 = st.selectbox("Person 1", t_p1_opts, index=t_p1_opts.index(tr_row['name_1']), key=f"ed_tn1_{t['id']}_{date_str}")
                                            ed_t_d1 = st.date_input("Person 1 Date", value=tr_d1, key=f"ed_td1_{t['id']}_{date_str}")
                                            ed_t_n2 = st.selectbox("Person 2", t_p2_opts, index=t_p2_opts.index(tr_row['name_2']), key=f"ed_tn2_{t['id']}_{date_str}")
                                            ed_t_d2 = st.date_input("Person 2 Date", value=tr_d2, key=f"ed_td2_{t['id']}_{date_str}")
                                            ed_t_24 = st.checkbox("Full 24h (0700-0700)", value=(float(tr_row['total_hours']) >= 24.0), key=f"ed_t24_{t['id']}_{date_str}")
                                            et_c1, et_c2 = st.columns(2)
                                            ed_t_s = et_c1.text_input("Start", value=str(tr_row['start_time']), key=f"ed_ts_{t['id']}_{date_str}")
                                            ed_t_e = et_c2.text_input("End", value=str(tr_row['end_time']), key=f"ed_te_{t['id']}_{date_str}")
                                            if st.form_submit_button("💾 Save Changes", type="primary", use_container_width=True):
                                                if ed_t_24:
                                                    new_s, new_e, new_h = "0700", "0700", 24.0
                                                else:
                                                    new_s, new_e = ed_t_s.strip(), ed_t_e.strip()
                                                    new_h = calc_hours(new_s, new_e)
                                                d1_s = ed_t_d1.strftime("%Y-%m-%d")
                                                d2_s = ed_t_d2.strftime("%Y-%m-%d")
                                                conn = get_db_connection()
                                                try:
                                                    c = conn.cursor()
                                                    c.execute(
                                                        "UPDATE Shift_Trades_V3 SET Date_1=%s, Name_1=%s, Date_2=%s, Name_2=%s, Start_Time=%s, End_Time=%s, Total_Hours=%s WHERE id=%s",
                                                        (d1_s, ed_t_n1, d2_s, ed_t_n2, new_s, new_e, new_h, t['id'])
                                                    )
                                                    mark_past_dates_for_resync(c, [str(tr_row['date_1']), str(tr_row['date_2']), d1_s, d2_s])
                                                    log_audit_event(c, "Shift Trade Edited", f"{d1_s} / {d2_s}", f"Edited Trade: {ed_t_n1} ({d1_s}) <-> {ed_t_n2} ({d2_s}) ({new_s}-{new_e}, {new_h}h)")
                                                    conn.commit()
                                                finally:
                                                    conn.close()
                                                st.rerun()
                                    if st.button("🗑 Cancel Trade", key=f"del_trade_{t['id']}_{date_str}", use_container_width=True):
                                        conn = get_db_connection()
                                        try:
                                            c = conn.cursor()
                                            c.execute("DELETE FROM Shift_Trades_V3 WHERE id = %s", (t['id'],))
                                            mark_past_dates_for_resync(c, [date_str] + (all_trades_df[all_trades_df['id'] == t['id']][['date_1', 'date_2']].values.flatten().tolist() if not all_trades_df.empty else []))
                                            log_audit_event(c, "Shift Trade Cancelled", date_str, f"Cancelled Trade: {t['Off_Name']} <-> {t['Work_Name']} ({hrs}h)")
                                            conn.commit()
                                        finally:
                                            conn.close()
                                        st.rerun()
                else:
                    st.write("")

# ==========================================
# PAGE 4: TRAINING & EVENTS CALENDAR
# ==========================================
elif selected_page == "📆 Training & Events":
    st.subheader("📆 Training & Events")

    if is_admin:
        ev_tabs = st.tabs(["📅 Calendar View", "✍️ Log New Event", "📥 Bulk Import Training"])
        tab_ev_cal = ev_tabs[0]
        tab_ev_log = ev_tabs[1]
        tab_ev_import = ev_tabs[2]
    else:
        tab_ev_cal = st.container()
        tab_ev_log = None
        tab_ev_import = None

    with tab_ev_cal:
        cal_col1, cal_col2, cal_col3 = st.columns([1, 1, 4])
        with cal_col1:
            selected_month = st.selectbox("Month", range(1, 13), index=target_date.month - 1, format_func=lambda x: calendar.month_name[x], key="ev_month")
        with cal_col2:
            selected_year = st.selectbox("Year", dynamic_years, index=dynamic_years.index(target_date.year), key="ev_year")
        with cal_col3:
            st.markdown(
                "<div style='padding-top: 32px; font-size: 0.9em; color: #555;'>"
                "📚 Training &nbsp;|&nbsp; 📘 OI Review &nbsp;|&nbsp; 🏢 Building &nbsp;|&nbsp; 🪖 RSD &nbsp;|&nbsp; 🗣️ Meeting &nbsp;|&nbsp; 🔍 Inspection"
                "</div>",
                unsafe_allow_html=True
            )

        if is_admin:
            with st.expander("➕ Quick Add Event or Multi-Day RSD Weekend", expanded=False):
                with st.form("cal_quick_event_form", clear_on_submit=True):
                    qev_r1_c1, qev_r1_c2, qev_r1_c3 = st.columns([1.3, 1.2, 1.5])
                    q_e_dates = qev_r1_c1.date_input(
                        "Event Date(s)",
                        value=(target_date, target_date),
                        help="Pick one date (click twice) or a start and end date for multi-day events like 2–4 day RSD weekends.",
                        key="cal_qev_dt"
                    )
                    q_e_type = qev_r1_c2.selectbox("Event Type", EVENT_TYPE_OPTIONS, key="cal_qev_type")
                    q_e_desc = qev_r1_c3.text_input(
                        "Description (Optional for RSD)",
                        placeholder="Leave blank for RSD, or enter details...",
                        key="cal_qev_desc"
                    )
                    qev_r2_c1, qev_r2_c2, qev_r2_c3, qev_r2_c4 = st.columns([1.3, 1.3, 0.7, 0.7])
                    q_inst_cands = sorted(list(set(on_duty_dropdown_list).union(admin_names)))
                    q_e_inst = qev_r2_c1.selectbox("Instructor (Optional)", ["-- None --"] + q_inst_cands, key="cal_qev_inst")
                    q_e_inst_custom = qev_r2_c2.text_input("Custom Instructor (Optional)", placeholder="Leave blank if N/A", key="cal_qev_inst_c")
                    q_e_start = qev_r2_c3.text_input("Start", "", placeholder="Optional", key="cal_qev_s")
                    q_e_end = qev_r2_c4.text_input("End", "", placeholder="Optional", key="cal_qev_e")

                    if st.form_submit_button("💾 Save Event(s)", type="primary", use_container_width=True):
                        q_dates_list = expand_event_date_range(q_e_dates)
                        q_final_desc = q_e_desc.strip() if q_e_desc.strip() else (q_e_type if is_rsd_event_type(q_e_type) else "")
                        if not q_dates_list:
                            st.error("Please select at least one valid date.")
                        elif not q_final_desc:
                            st.error("Please enter a description.")
                        else:
                            q_final_inst = q_e_inst_custom.strip() if q_e_inst_custom.strip() else q_e_inst
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("SELECT Target_Date, Event_Type, Description FROM Station_Events WHERE Target_Date = ANY(%s)", (q_dates_list,))
                                ex_ev_keys = {(str(r[0]).strip(), str(r[1]).strip(), str(r[2]).strip()) for r in c.fetchall()}
                                ins_ev_rows = []
                                sk_ev_cnt = 0
                                for d_ev in q_dates_list:
                                    k_ev = (d_ev, q_e_type, q_final_desc)
                                    if k_ev in ex_ev_keys:
                                        sk_ev_cnt += 1
                                        continue
                                    ins_ev_rows.append((d_ev, q_e_type, q_final_desc, q_e_start.strip(), q_e_end.strip(), q_final_inst))
                                    ex_ev_keys.add(k_ev)
                                if ins_ev_rows:
                                    c.executemany(
                                        "INSERT INTO Station_Events (Target_Date, Event_Type, Description, Start_Time, End_Time, Instructor) VALUES (%s, %s, %s, %s, %s, %s)",
                                        ins_ev_rows
                                    )
                                span_lbl = f"{q_dates_list[0]} to {q_dates_list[-1]}" if len(q_dates_list) > 1 else q_dates_list[0]
                                log_audit_event(
                                    c,
                                    "Event Added",
                                    span_lbl,
                                    f"Added {q_e_type}: {q_final_desc} across {len(ins_ev_rows)} day(s) ({format_event_time_span(q_e_start, q_e_end) or 'Flexible'}, Instructor: {q_final_inst})"
                                )
                                conn.commit()
                            finally:
                                conn.close()
                            dup_note = f" ({sk_ev_cnt} duplicate day(s) skipped)" if sk_ev_cnt else ""
                            st.success(f"Added **{q_final_desc}** to {len(ins_ev_rows)} day(s)!{dup_note}")
                            time.sleep(0.4)
                            st.rerun()

        st.divider()
        cal_matrix = calendar.monthcalendar(selected_year, selected_month)
        days_of_week = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        header_cols = st.columns(7)
        for i, day_name in enumerate(days_of_week):
            header_cols[i].markdown(f"<h5 style='text-align: center;'>{day_name}</h5>", unsafe_allow_html=True)

        instructor_edit_opts = ["-- None --"] + sorted(list(set(all_names).union(admin_names)))

        for week in cal_matrix:
            week_cols = st.columns(7)
            for i, day in enumerate(week):
                with week_cols[i]:
                    if day != 0:
                        current_date = datetime.date(selected_year, selected_month, day)
                        date_str = current_date.strftime("%Y-%m-%d")
                        cal_shift_mod = (current_date - anchor_date).days % 3
                        if cal_shift_mod == 0:
                            shift_color, shift_name = "#F44336", "A-Shift"
                        elif cal_shift_mod == 1:
                            shift_color, shift_name = "#2196F3", "B-Shift"
                        else:
                            shift_color, shift_name = "#4CAF50", "C-Shift"

                        day_events = events_df[events_df['target_date'] == date_str] if not events_df.empty else pd.DataFrame()

                        with st.container(border=True):
                            st.markdown(f"<div style='background-color:{shift_color}; color:white; padding: 6px 4px; border-radius: 4px; font-size: 1.25em; font-weight: 800; margin-bottom: 6px; text-align: center;'>{day} | {shift_name}</div>", unsafe_allow_html=True)

                            if not day_events.empty:
                                for _, ev in day_events.iterrows():
                                    icon = get_event_icon(ev['event_type'])
                                    instructor_val = str(ev.get('instructor') or "").strip()
                                    if instructor_val.lower() in ("nan", "none"):
                                        instructor_val = ""
                                    has_inst = instructor_val not in ("", "-- None --", "-")
                                    pop_label = f"{icon} {ev['description']}"
                                    if has_inst:
                                        pop_label += f" ({instructor_val})"

                                    with st.popover(pop_label, use_container_width=True):
                                        st.markdown(f"**{icon} {ev['event_type']}**")
                                        t_span_disp = format_event_time_span(ev.get('start_time'), ev.get('end_time'))
                                        if t_span_disp:
                                            st.write(f"⏱️ {t_span_disp}")
                                        st.write(f"📝 {ev['description']}")
                                        if has_inst:
                                            st.write(f"👨‍🏫 **Instructor:** {instructor_val}")

                                        if is_admin:
                                            st.divider()
                                            with st.form(f"edit_ev_cal_form_{ev['id']}"):
                                                ed_ev_dt = st.date_input("Date", value=current_date, key=f"ed_evd_{ev['id']}")
                                                et_opts = EVENT_TYPE_OPTIONS if ev['event_type'] in EVENT_TYPE_OPTIONS else [ev['event_type']] + EVENT_TYPE_OPTIONS
                                                ed_ev_type = st.selectbox("Event Type", et_opts, index=et_opts.index(ev['event_type']), key=f"ed_evt_{ev['id']}")
                                                ed_ev_desc = st.text_input("Description", value=str(ev['description']), key=f"ed_evdesc_{ev['id']}")
                                                ed_ev_inst = st.text_input("Instructor (Optional)", value=(instructor_val if has_inst else ""), placeholder="e.g., Capt. Lambert", key=f"ed_evi_{ev['id']}")
                                                et_c1, et_c2 = st.columns(2)
                                                ed_ev_s = et_c1.text_input("Start", value="" if pd.isna(ev.get('start_time')) else str(ev.get('start_time')), placeholder="Optional", key=f"ed_evs_{ev['id']}")
                                                ed_ev_e = et_c2.text_input("End", value="" if pd.isna(ev.get('end_time')) else str(ev.get('end_time')), placeholder="Optional", key=f"ed_eve_{ev['id']}")
                                                if st.form_submit_button("💾 Save Changes", type="primary", use_container_width=True):
                                                    final_ed_desc = ed_ev_desc.strip() if ed_ev_desc.strip() else (ed_ev_type if is_rsd_event_type(ed_ev_type) else "")
                                                    if not final_ed_desc:
                                                        st.error("Description cannot be blank.")
                                                    else:
                                                        new_dt_s = ed_ev_dt.strftime("%Y-%m-%d")
                                                        new_inst_s = ed_ev_inst.strip() if ed_ev_inst.strip() else "-- None --"
                                                        conn = get_db_connection()
                                                        try:
                                                            c = conn.cursor()
                                                            c.execute(
                                                                "UPDATE Station_Events SET Target_Date=%s, Event_Type=%s, Description=%s, Start_Time=%s, End_Time=%s, Instructor=%s WHERE id=%s",
                                                                (new_dt_s, ed_ev_type, final_ed_desc, ed_ev_s.strip(), ed_ev_e.strip(), new_inst_s, int(ev['id']))
                                                            )
                                                            log_audit_event(c, "Event Edited", new_dt_s, f"Edited {ed_ev_type}: {final_ed_desc} (Instructor: {new_inst_s})")
                                                            conn.commit()
                                                        finally:
                                                            conn.close()
                                                        st.rerun()

                                            if st.button("🗑️ Cancel Event", key=f"del_ev_cal_{ev['id']}", use_container_width=True):
                                                conn = get_db_connection()
                                                try:
                                                    c = conn.cursor()
                                                    c.execute("DELETE FROM Station_Events WHERE id = %s", (int(ev['id']),))
                                                    log_audit_event(c, "Event Deleted", date_str, f"Deleted {ev['event_type']}: {ev['description']}")
                                                    conn.commit()
                                                finally:
                                                    conn.close()
                                                st.rerun()
                    else:
                        st.write("")

    if tab_ev_log is not None:
        with tab_ev_log:
            ev_col1, ev_col2 = st.columns([1, 1])
            with ev_col1:
                with st.form("event_form", clear_on_submit=True):
                    st.markdown("#### 📝 Add New Event")
                    e_date_range = st.date_input(
                        "Event Date(s)",
                        value=(target_date, target_date),
                        help="Select a single date (click twice) or pick a start and end date for multi-day events (e.g., 2–4 day RSD weekends)."
                    )
                    e_type = st.selectbox("Event Type", EVENT_TYPE_OPTIONS)

                    instructor_cands = sorted(list(set(on_duty_dropdown_list).union(admin_names)))
                    e_instructor = st.selectbox("Instructor (if applicable)", ["-- None --"] + instructor_cands)
                    e_instructor_custom = st.text_input("OR Custom Instructor Name / Title (Optional)", placeholder="e.g., AC McNamara (Chief of Training)")

                    e_desc = st.text_input(
                        "Description (Optional for RSD — defaults to Event Type)",
                        placeholder="e.g., Live Fire Training, OI 32-01, Bldg. 820, or leave blank for RSD..."
                    )
                    t_col1, t_col2 = st.columns(2)
                    e_start = t_col1.text_input("Start Time (Optional, e.g., 0900)", "")
                    e_end = t_col2.text_input("End Time (Optional, e.g., 1100)", "")

                    if st.form_submit_button("Save Event(s)", type="primary"):
                        ev_dates_list = expand_event_date_range(e_date_range)
                        final_desc = e_desc.strip() if e_desc.strip() else (e_type if is_rsd_event_type(e_type) else "")
                        if not ev_dates_list:
                            st.error("Please select at least one valid date.")
                        elif not final_desc:
                            st.error("Please enter a description.")
                        else:
                            final_inst = e_instructor_custom.strip() if e_instructor_custom.strip() else e_instructor
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("SELECT Target_Date, Event_Type, Description FROM Station_Events WHERE Target_Date = ANY(%s)", (ev_dates_list,))
                                ex_ev_keys = {(str(r[0]).strip(), str(r[1]).strip(), str(r[2]).strip()) for r in c.fetchall()}
                                ins_ev_rows = []
                                sk_ev_cnt = 0
                                for d_ev in ev_dates_list:
                                    k_ev = (d_ev, e_type, final_desc)
                                    if k_ev in ex_ev_keys:
                                        sk_ev_cnt += 1
                                        continue
                                    ins_ev_rows.append((d_ev, e_type, final_desc, e_start.strip(), e_end.strip(), final_inst))
                                    ex_ev_keys.add(k_ev)
                                if ins_ev_rows:
                                    c.executemany(
                                        "INSERT INTO Station_Events (Target_Date, Event_Type, Description, Start_Time, End_Time, Instructor) VALUES (%s, %s, %s, %s, %s, %s)",
                                        ins_ev_rows
                                    )
                                span_lbl = f"{ev_dates_list[0]} to {ev_dates_list[-1]}" if len(ev_dates_list) > 1 else ev_dates_list[0]
                                log_audit_event(
                                    c,
                                    "Event Added",
                                    span_lbl,
                                    f"Added {e_type}: {final_desc} across {len(ins_ev_rows)} day(s) ({format_event_time_span(e_start, e_end) or 'Flexible'}, Instructor: {final_inst})"
                                )
                                conn.commit()
                            finally:
                                conn.close()
                            dup_note = f" ({sk_ev_cnt} duplicate day(s) skipped)" if sk_ev_cnt else ""
                            st.success(f"Logged **{final_desc}** across {len(ins_ev_rows)} day(s)!{dup_note}")
                            time.sleep(0.4)
                            st.rerun()
            with ev_col2:
                st.markdown(f"#### **Events on {target_date_str}:**")
                day_events = events_df[events_df['target_date'] == target_date_str] if not events_df.empty else pd.DataFrame()
                if day_events.empty:
                    st.info("No events logged for this date.")
                else:
                    for _, ev in day_events.iterrows():
                        with st.container(border=True):
                            cols = st.columns([4, 1])
                            ev_icon = get_event_icon(ev['event_type'])
                            t_span_disp = format_event_time_span(ev.get('start_time'), ev.get('end_time'))
                            t_suffix = f" ({t_span_disp})" if t_span_disp else ""
                            ev_t_s = str(ev.get('event_type') or '').strip()
                            ev_d_s = str(ev.get('description') or '').strip()
                            if not ev_d_s or ev_d_s.lower() == ev_t_s.lower():
                                cols[0].markdown(f"{ev_icon} **{ev_t_s}**{t_suffix}")
                            else:
                                cols[0].markdown(f"{ev_icon} **{ev_t_s}**: {ev_d_s}{t_suffix}")

                            instructor_val = ev.get('instructor')
                            if pd.notna(instructor_val) and str(instructor_val).strip() not in ["", "-- None --", "-"]:
                                cols[0].caption(f"👨‍🏫 **Instructor:** {instructor_val}")

                            if cols[1].button("🗑", key=f"del_ev_list_{ev['id']}", use_container_width=True):
                                conn = get_db_connection()
                                try:
                                    c = conn.cursor()
                                    c.execute("DELETE FROM Station_Events WHERE id = %s", (int(ev['id']),))
                                    log_audit_event(c, "Event Deleted", target_date_str, f"Deleted {ev['event_type']}: {ev['description']}")
                                    conn.commit()
                                finally:
                                    conn.close()
                                st.rerun()

    if tab_ev_import is not None:
        with tab_ev_import:
            st.markdown("#### 📥 Bulk Import Training, OI Reviews & Base Building Classes")
            st.caption("Upload a Rickenbacker Training Schedule Excel file (`.xlsx`) or use the 1-Click 2027 B-Shift preload below. Multi-topic days are automatically split into individual classes paired with their assigned instructor, and duplicate entries are safely skipped.")

            imp_col1, imp_col2 = st.columns([1, 1.15])

            with imp_col1:
                with st.container(border=True):
                    st.markdown("##### 🚀 1-Click Preload: 2027 B-Shift Schedule (166 Events)")
                    st.markdown(
                        "- **82** Monthly Training & Exercise sessions (`📚 Training`)  \n"
                        "- **42** Operating Instructions (`📘 OI Review`)  \n"
                        "- **42** Base Building Classes (`🏢 Building Familiarization`)  \n"
                        "- December buffer days (`2027-12-23` & `2027-12-29`) are **skipped**"
                    )
                    pt_c1, pt_c2 = st.columns(2)
                    pre_start = pt_c1.text_input("Default Start Time (Optional)", value="", placeholder="Leave blank for flexible", key="pre_imp_s")
                    pre_end = pt_c2.text_input("Default End Time (Optional)", value="", placeholder="Leave blank for flexible", key="pre_imp_e")
                    replace_existing_2027 = st.checkbox(
                        "Replace any existing 2027 B-Shift Training / OI / Building entries first",
                        value=False,
                        help="Leave unchecked to safely append while skipping exact duplicates."
                    )

                    if st.button("📥 Import All 166 B-Shift 2027 Events", type="primary", use_container_width=True):
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            if replace_existing_2027:
                                b_dates_2027 = sorted(list({e[0] for e in B_SHIFT_2027_TRAINING_EVENTS}))
                                c.execute(
                                    "DELETE FROM Station_Events WHERE Target_Date = ANY(%s) AND Event_Type IN ('Training', 'OI Review', 'Building Familiarization')",
                                    (b_dates_2027,)
                                )
                            c.execute("SELECT Target_Date, Event_Type, Description FROM Station_Events")
                            existing_keys = {(str(r[0]).strip(), str(r[1]).strip(), str(r[2]).strip()) for r in c.fetchall()}

                            to_insert = []
                            skipped_dupes = 0
                            for dt_s, ev_t, desc_s, inst_s in B_SHIFT_2027_TRAINING_EVENTS:
                                key = (dt_s, ev_t, desc_s)
                                if key in existing_keys:
                                    skipped_dupes += 1
                                    continue
                                to_insert.append((dt_s, ev_t, desc_s, pre_start.strip(), pre_end.strip(), inst_s))
                                existing_keys.add(key)

                            if to_insert:
                                c.executemany(
                                    "INSERT INTO Station_Events (Target_Date, Event_Type, Description, Start_Time, End_Time, Instructor) VALUES (%s, %s, %s, %s, %s, %s)",
                                    to_insert
                                )
                            log_audit_event(
                                c,
                                "Training Schedule Imported",
                                "2027-01-01 to 2027-12-31",
                                f"Imported {len(to_insert)} B-Shift 2027 training/OI/building events ({skipped_dupes} duplicates skipped)"
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"✅ Imported **{len(to_insert)}** events into the Training Calendar! ({skipped_dupes} duplicates skipped)")
                        time.sleep(0.4)
                        st.rerun()

                with st.expander("👀 Preview Built-In 2027 B-Shift Schedule (166 Events)"):
                    pre_df = pd.DataFrame(
                        B_SHIFT_2027_TRAINING_EVENTS,
                        columns=["Date", "Event Type", "Description", "Instructor"]
                    )
                    st.dataframe(pre_df, use_container_width=True, hide_index=True, height=340)

            with imp_col2:
                with st.container(border=True):
                    st.markdown("##### 📄 Upload Any Shift Training Schedule (`.xlsx`)")
                    st.caption("Upload an updated B-Shift schedule or an A-Shift / C-Shift / future-year Excel workbook using the same first-tab layout.")
                    up_sched_file = st.file_uploader("Upload Training Schedule Excel File", type=["xlsx"], key="train_sched_xlsx_up")
                    ut_c1, ut_c2 = st.columns(2)
                    up_def_start = ut_c1.text_input("Default Start Time (Optional)", value="", placeholder="Blank = flexible", key="up_imp_s")
                    up_def_end = ut_c2.text_input("Default End Time (Optional)", value="", placeholder="Blank = flexible", key="up_imp_e")
                    up_inc_buf = st.checkbox("Include Make-Up / Holiday Buffer Days", value=False, key="up_inc_buf")

                    if up_sched_file is not None:
                        try:
                            xls_up = pd.ExcelFile(up_sched_file)
                            sel_sheet = st.selectbox("Select Worksheet Tab", xls_up.sheet_names, index=0, key="up_sched_sheet")
                            raw_up_df = pd.read_excel(xls_up, sheet_name=sel_sheet)
                            parsed_up_events = parse_training_schedule_dataframe(
                                raw_up_df,
                                default_start=up_def_start.strip(),
                                default_end=up_def_end.strip(),
                                include_buffer_days=up_inc_buf
                            )
                            if not parsed_up_events:
                                st.warning("No dated training, OI, or building events were detected on this tab.")
                            else:
                                prev_up_df = pd.DataFrame(
                                    parsed_up_events,
                                    columns=["Date", "Event Type", "Description", "Start Time", "End Time", "Instructor"]
                                )
                                st.success(f"Detected **{len(prev_up_df)}** events ready to import.")
                                st.dataframe(prev_up_df, use_container_width=True, hide_index=True, height=260)

                                up_replace_dates = st.checkbox(
                                    "Replace existing Training / OI / Building entries on these exact dates before importing",
                                    value=False,
                                    key="up_rep_dates"
                                )
                                if st.button(f"📥 Commit {len(parsed_up_events)} Events to Training Calendar", type="primary", use_container_width=True):
                                    conn = get_db_connection()
                                    try:
                                        c = conn.cursor()
                                        if up_replace_dates:
                                            up_dates = sorted(list({e[0] for e in parsed_up_events}))
                                            c.execute(
                                                "DELETE FROM Station_Events WHERE Target_Date = ANY(%s) AND Event_Type IN ('Training', 'OI Review', 'Building Familiarization')",
                                                (up_dates,)
                                            )
                                        c.execute("SELECT Target_Date, Event_Type, Description FROM Station_Events")
                                        ex_keys = {(str(r[0]).strip(), str(r[1]).strip(), str(r[2]).strip()) for r in c.fetchall()}

                                        ins_rows = []
                                        sk_cnt = 0
                                        for row_ev in parsed_up_events:
                                            k = (row_ev[0], row_ev[1], row_ev[2])
                                            if k in ex_keys:
                                                sk_cnt += 1
                                                continue
                                            ins_rows.append(row_ev)
                                            ex_keys.add(k)

                                        if ins_rows:
                                            c.executemany(
                                                "INSERT INTO Station_Events (Target_Date, Event_Type, Description, Start_Time, End_Time, Instructor) VALUES (%s, %s, %s, %s, %s, %s)",
                                                ins_rows
                                            )
                                        min_d = min(e[0] for e in parsed_up_events)
                                        max_d = max(e[0] for e in parsed_up_events)
                                        log_audit_event(
                                            c,
                                            "Training Schedule Imported",
                                            f"{min_d} to {max_d}",
                                            f"Imported {len(ins_rows)} events from '{up_sched_file.name}' tab '{sel_sheet}' ({sk_cnt} duplicates skipped)"
                                        )
                                        conn.commit()
                                    finally:
                                        conn.close()
                                    st.success(f"✅ Imported **{len(ins_rows)}** events from `{up_sched_file.name}`! ({sk_cnt} duplicates skipped)")
                                    time.sleep(0.4)
                                    st.rerun()
                        except Exception as xls_err:
                            st.error(f"Could not read Excel schedule: {xls_err}")

# ==========================================
# PAGE 5: SEAT STATISTICS
# ==========================================
elif selected_page == "📊 Seat Statistics":
    st.subheader("📊 Historical Seat Balances")
    st.markdown("This tracker automatically logs how many hours each person has spent in the rotating positions, as well as the number of times they have pulled each Alarm Room watch.")

    if not stats_df.empty:
        pivot_df = stats_df.pivot(index='name', columns='position', values='total_hours').fillna(0)

        # Dynamic height calculation to remove inner scrollbars
        stats_height = (len(pivot_df) * 35) + 40

        st.markdown("#### 🕒 Structural Seat Balance (Total Hours)")
        display_cols = [c for c in ["E-221 Driver/Operator", "E-221 Firefighter 1", "E-221 Firefighter 2", "R-221 Driver/Operator", "R-221 Firefighter 1", "ARO 0700-1200 (Float)"] if c in pivot_df.columns]
        if display_cols:
            st.dataframe(pivot_df[display_cols], use_container_width=True, height=stats_height)
        else:
            st.info("No rotating seat hours logged yet.")

        st.divider()

        st.markdown("#### 👁️ Alarm Room Watches (Total Count)")
        watch_cols = [c for c in ["Watch: 0700-1200", "Watch: 1200-1700", "Watch: 1700-2200", "Watch: 2200-0600", "Watch: 0600-0700"] if c in pivot_df.columns]
        if watch_cols:
            st.dataframe(pivot_df[watch_cols].astype(int), use_container_width=True, height=stats_height)
        else:
            st.info("No watches logged to history yet.")
    else:
        st.info("No roster history saved yet.")

# ==========================================
# PAGE 6: DATA ENTRY & MANAGEMENT (ADMIN ONLY)
# ==========================================
elif selected_page == "✍️ Data Entry" and is_admin:
    st.subheader("✍️ Data Entry & Roster Management")

    de_tabs = st.tabs(["🏖️ Leave", "💰 Overtime", "🔀 Shift Trades", "🚒 Shift Roster", "⏱️ OT Canvass List", "🚒 Apparatus Status", "🔔 Recurring Reminders", "💾 Backups"])

    # ----------------------------------------
    # TAB 1: ENTER LEAVE
    # ----------------------------------------
    with de_tabs[0]:
        st.markdown("#### 🏖️ Enter Leave")
        c1, c2 = st.columns([1, 1])
        with c1:
            with st.form("leave_form", clear_on_submit=True):
                l_date_range = st.date_input("Target Date(s)", value=(target_date, target_date))
                l_name = st.selectbox("Personnel", all_names)
                leave_types = sorted([
                    "Annual Leave", "Sick Leave", "Paternity Leave", "Union Leave", "Bereavement Leave",
                    "Medical Leave", "Military Leave", "Jury Duty", "NFPA Physical",
                    "Personal Leave", "Disability Leave", "Training"
                ])
                l_type = st.selectbox("Leave Type", leave_types)
                l_24h = st.checkbox("Full 24h Shift (0700-0700)", value=True, key="l_24")
                time_col1, time_col2 = st.columns(2)
                l_start = time_col1.text_input("Start Time (e.g., 0700)", "0700", key="l_s")
                l_end = time_col2.text_input("End Time (e.g., 0700)", "0700", key="l_e")

                if st.form_submit_button("Save Leave", type="primary"):
                    if isinstance(l_date_range, (tuple, list)):
                        start_dt = l_date_range[0]
                        end_dt = l_date_range[1] if len(l_date_range) > 1 else l_date_range[0]
                    else:
                        start_dt = end_dt = l_date_range

                    delta = end_dt - start_dt
                    dates_to_log = []
                    anchor = datetime.date(2026, 9, 16)
                    for i in range(delta.days + 1):
                        cur_dt = start_dt + datetime.timedelta(days=i)
                        cur_dt_str = cur_dt.strftime("%Y-%m-%d")
                        if not is_person_active_on_date(l_name, cur_dt_str):
                            continue
                        p_shift, p_sched = get_effective_assignment_on_date(l_name, cur_dt_str)
                        if p_sched == 'Admin':
                            if cur_dt.weekday() < 5:
                                dates_to_log.append(cur_dt_str)
                        else:
                            s_mod = (cur_dt - anchor).days % 3
                            day_s = "A" if s_mod == 0 else ("B" if s_mod == 1 else "C")
                            if p_shift == day_s:
                                dates_to_log.append(cur_dt_str)

                    if not dates_to_log:
                        st.error("No assigned shift days found in that range for this person.")
                    else:
                        if l_24h:
                            l_start, l_end, l_hours = "0700", "0700", 24.0
                        else:
                            l_hours = calc_hours(l_start, l_end)

                        unlocked_all = []
                        de_l_conflicts = []
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            for d in dates_to_log:
                                ov_c = find_overlapping_entries(c, "Leave_Ledger", d, l_name, l_start, l_end, l_hours)
                                if ov_c:
                                    de_l_conflicts.append(f"{d}: {', '.join(ov_c)}")
                            if not de_l_conflicts:
                                inserts = [(d, l_name, l_type, l_start, l_end, l_hours) for d in dates_to_log]
                                c.executemany(
                                    "INSERT INTO Leave_Ledger (Target_Date, Name, Leave_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                    inserts
                                )
                                for d in dates_to_log:
                                    u_seats, _ = unlock_seats_for_leave(c, d, l_name, l_start, l_end, l_hours)
                                    unlocked_all.extend(u_seats)
                                date_span_str = f"{dates_to_log[0]} to {dates_to_log[-1]}" if len(dates_to_log) > 1 else dates_to_log[0]
                                mark_past_dates_for_resync(c, dates_to_log)
                                log_audit_event(c, "Leave Logged", date_span_str, f"Logged {l_type} for {l_name}: {len(dates_to_log)} shift(s) ({l_start}-{l_end}, {l_hours}h/shift)")
                                conn.commit()
                        finally:
                            conn.close()
                        if de_l_conflicts:
                            st.error(f"⚠️ Duplicate / Overlapping Leave blocked for {l_name} — already logged on: {'; '.join(de_l_conflicts)}")
                        else:
                            unlock_msg = f" Auto-unlocked seat(s) to Auto: {', '.join(unlocked_all)}." if unlocked_all else ""
                            st.success(f"Logged {len(dates_to_log)} shift(s) of leave for {l_name}.{unlock_msg}")
                            time.sleep(0.4)
                            st.rerun()

        with c2:
            with st.container(border=True):
                st.markdown("##### 🚀 1-Click Preload: Official 2027 Leave Calendar (368 Entries)")
                st.markdown(
                    "- **356** Annual Leave *(includes `2027-01-28` McNamara `1500-0700`, `2027-02-15` Staggs `0700-1500`, `2027-11-25` Moeller, `2028-01-01` Elswick & Payne, `2028-01-02` Hurst; `2027-07-03` Bissett 1 excluded)*  \n"
                    "- **9** Sick Leave *(Atkins)*  \n"
                    "- **2** NFPA Physical *(Ross, Eagle)*  \n"
                    "- **1** Personal Leave *(McKee)*"
                )

                # Resolve embedded 2027 names live against Supabase Personnel table
                resolved_2027_rows = []
                unmatched_2027_names = set()
                for d_s, raw_nm, l_tp, s_tm, e_tm, hrs_v in RFD_2027_LEAVE_ENTRIES:
                    dt_obj_l = datetime.datetime.strptime(d_s, "%Y-%m-%d").date()
                    day_sh_l = ["A", "B", "C"][(dt_obj_l - anchor_date).days % 3]
                    m_nm, is_ok = resolve_leave_personnel_name(raw_nm, all_personnel_df, day_shift=day_sh_l)
                    if not is_ok:
                        unmatched_2027_names.add(raw_nm)
                    resolved_2027_rows.append((d_s, m_nm, l_tp, s_tm, e_tm, float(hrs_v)))

                if unmatched_2027_names:
                    st.warning(f"⚠️ Not currently in `Personnel` (will still import as written): **{', '.join(sorted(unmatched_2027_names))}**")
                else:
                    st.success("✅ All 32 personnel names matched to your live `Personnel` roster!")

                replace_existing_2027_leave = st.checkbox(
                    "Replace existing leave entries across 2027-01-01 to 2028-01-02 before importing",
                    value=False,
                    key="rep_2027_leave_chk",
                    help="Leave unchecked to safely append while automatically skipping any overlapping/duplicate entries."
                )

                if st.button("📥 Import All 368 Official 2027 Leave Entries", type="primary", use_container_width=True, key="btn_import_2027_leave"):
                    conn = get_db_connection()
                    try:
                        c = conn.cursor()
                        if replace_existing_2027_leave:
                            c.execute(
                                "DELETE FROM Leave_Ledger WHERE Target_Date >= '2027-01-01' AND Target_Date <= '2028-01-02'"
                            )
                        # Load existing Leave_Ledger rows across the target window once for fast overlap checks
                        c.execute(
                            "SELECT Target_Date, Name, Start_Time, End_Time, Total_Hours FROM Leave_Ledger WHERE Target_Date >= '2027-01-01' AND Target_Date <= '2028-01-02'"
                        )
                        existing_windows = {}
                        for ex_dt, ex_nm, ex_st, ex_et, ex_hr in c.fetchall():
                            k_ex = (str(ex_dt).strip(), clean_display_name(ex_nm).lower())
                            existing_windows.setdefault(k_ex, []).append(get_shift_slice_bounds(ex_st, ex_et, ex_hr))

                        to_insert_lv = []
                        skipped_lv = 0
                        for row_lv in resolved_2027_rows:
                            r_dt, r_nm, r_tp, r_st, r_et, r_hr = row_lv
                            k_new = (r_dt, clean_display_name(r_nm).lower())
                            n_s, n_e = get_shift_slice_bounds(r_st, r_et, r_hr)
                            if any(max(n_s, ex_s) < min(n_e, ex_e) for ex_s, ex_e in existing_windows.get(k_new, [])):
                                skipped_lv += 1
                                continue
                            to_insert_lv.append(row_lv)
                            existing_windows.setdefault(k_new, []).append((n_s, n_e))

                        if to_insert_lv:
                            c.executemany(
                                "INSERT INTO Leave_Ledger (Target_Date, Name, Leave_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                to_insert_lv
                            )
                            for r_dt, r_nm, _, r_st, r_et, r_hr in to_insert_lv:
                                unlock_seats_for_leave(c, r_dt, r_nm, r_st, r_et, r_hr)
                            mark_past_dates_for_resync(c, [r[0] for r in to_insert_lv])

                        log_audit_event(
                            c,
                            "Bulk Leave Imported",
                            "2027-01-01 to 2028-01-02",
                            f"Imported {len(to_insert_lv)} official 2027/Jan-2028 leave entries ({skipped_lv} overlapping/duplicates skipped)"
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    st.success(f"✅ Imported **{len(to_insert_lv)}** leave entries! ({skipped_lv} duplicates/overlaps skipped)")
                    time.sleep(0.6)
                    st.rerun()

                with st.expander("👀 Preview Mapped 2027 Leave Entries (368 Rows)"):
                    prev_2027_lv_df = pd.DataFrame(
                        resolved_2027_rows,
                        columns=["Target_Date", "Name", "Leave_Type", "Start_Time", "End_Time", "Total_Hours"]
                    )
                    st.dataframe(prev_2027_lv_df, use_container_width=True, hide_index=True, height=320)

        st.divider()
        st.markdown("#### 📥 Upload Any Annual Leave Calendar Workbook (`.xlsx`)")
        st.caption("Upload a monthly RFD Leave Calendar workbook (like `RFD 2027 Leave CalendarOFFICIAL.xlsx` or future 2028+ calendars) or a flat Excel table. Review or edit any parsed entry below before committing.")

        up_leave_file = st.file_uploader("Upload Leave Calendar Excel File", type=["xlsx"], key="bulk_leave_xlsx_up")
        if up_leave_file is not None:
            try:
                parsed_lv_rows, skipped_lv_notes = parse_leave_calendar_workbook(up_leave_file, all_personnel_df)
                if not parsed_lv_rows:
                    st.warning("No leave entries were detected in this workbook.")
                else:
                    st.success(f"Detected **{len(parsed_lv_rows)}** leave entries ({len(skipped_lv_notes)} non-leave calendar notes automatically ignored).")
                    lv_edit_df = pd.DataFrame(parsed_lv_rows)
                    all_leave_type_opts = sorted([
                        "Annual Leave", "Sick Leave", "Paternity Leave", "Union Leave", "Bereavement Leave",
                        "Medical Leave", "Military Leave", "Jury Duty", "NFPA Physical",
                        "Personal Leave", "Disability Leave", "Training"
                    ])
                    edited_lv_import = st.data_editor(
                        lv_edit_df,
                        use_container_width=True,
                        hide_index=True,
                        height=340,
                        key="bulk_leave_editor",
                        column_config={
                            "Import": st.column_config.CheckboxColumn("Import", default=True),
                            "Leave_Type": st.column_config.SelectboxColumn("Leave Type", options=all_leave_type_opts, required=True),
                            "Total_Hours": st.column_config.NumberColumn("Hours", min_value=0.5, max_value=24.0, step=0.5),
                        },
                        disabled=["Shift", "Calendar_Text", "Notes"]
                    )

                    if skipped_lv_notes:
                        with st.expander(f"ℹ️ Ignored Non-Leave Calendar Notes ({len(skipped_lv_notes)})"):
                            st.dataframe(pd.DataFrame(skipped_lv_notes, columns=["Date", "Ignored Text"]), use_container_width=True, hide_index=True)

                    selected_lv_df = edited_lv_import[edited_lv_import["Import"] == True].copy()
                    up_lv_replace = st.checkbox(
                        "Replace existing leave entries across this file's date range before importing",
                        value=False,
                        key="up_lv_replace_chk"
                    )
                    if st.button(f"📥 Commit {len(selected_lv_df)} Selected Leave Entries to Calendar", type="primary", use_container_width=True, key="btn_commit_up_leave"):
                        if selected_lv_df.empty:
                            st.warning("No rows are checked for import.")
                        else:
                            min_dt_up = str(selected_lv_df["Target_Date"].min()).strip()
                            max_dt_up = str(selected_lv_df["Target_Date"].max()).strip()
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                if up_lv_replace:
                                    c.execute(
                                        "DELETE FROM Leave_Ledger WHERE Target_Date >= %s AND Target_Date <= %s",
                                        (min_dt_up, max_dt_up)
                                    )
                                c.execute(
                                    "SELECT Target_Date, Name, Start_Time, End_Time, Total_Hours FROM Leave_Ledger WHERE Target_Date >= %s AND Target_Date <= %s",
                                    (min_dt_up, max_dt_up)
                                )
                                ex_wins = {}
                                for ex_dt, ex_nm, ex_st, ex_et, ex_hr in c.fetchall():
                                    k_ex = (str(ex_dt).strip(), clean_display_name(ex_nm).lower())
                                    ex_wins.setdefault(k_ex, []).append(get_shift_slice_bounds(ex_st, ex_et, ex_hr))

                                ins_up_lv = []
                                sk_up_lv = 0
                                for _, r_u in selected_lv_df.iterrows():
                                    r_dt = str(r_u["Target_Date"]).strip()
                                    r_nm = str(r_u["Name"]).strip()
                                    r_tp = str(r_u["Leave_Type"]).strip()
                                    r_st = _norm_leave_hhmm(r_u["Start_Time"])
                                    r_et = _norm_leave_hhmm(r_u["End_Time"])
                                    r_hr = float(r_u["Total_Hours"])
                                    k_n = (r_dt, clean_display_name(r_nm).lower())
                                    n_s, n_e = get_shift_slice_bounds(r_st, r_et, r_hr)
                                    if any(max(n_s, ex_s) < min(n_e, ex_e) for ex_s, ex_e in ex_wins.get(k_n, [])):
                                        sk_up_lv += 1
                                        continue
                                    ins_up_lv.append((r_dt, r_nm, r_tp, r_st, r_et, r_hr))
                                    ex_wins.setdefault(k_n, []).append((n_s, n_e))

                                if ins_up_lv:
                                    c.executemany(
                                        "INSERT INTO Leave_Ledger (Target_Date, Name, Leave_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                        ins_up_lv
                                    )
                                    for r_dt, r_nm, _, r_st, r_et, r_hr in ins_up_lv:
                                        unlock_seats_for_leave(c, r_dt, r_nm, r_st, r_et, r_hr)
                                    mark_past_dates_for_resync(c, [r[0] for r in ins_up_lv])

                                log_audit_event(
                                    c,
                                    "Bulk Leave Imported",
                                    f"{min_dt_up} to {max_dt_up}",
                                    f"Imported {len(ins_up_lv)} leave entries from '{up_leave_file.name}' ({sk_up_lv} overlapping/duplicates skipped)"
                                )
                                conn.commit()
                            finally:
                                conn.close()
                            st.success(f"✅ Imported **{len(ins_up_lv)}** leave entries from `{up_leave_file.name}`! ({sk_up_lv} duplicates/overlaps skipped)")
                            time.sleep(0.6)
                            st.rerun()
            except Exception as lv_up_err:
                st.error(f"Could not parse Leave Calendar workbook: {lv_up_err}")

    # ----------------------------------------
    # TAB 2: ENTER OVERTIME
    # ----------------------------------------
    with de_tabs[1]:
        st.markdown("#### 💰 Enter Overtime / Temp Duty")
        c1, c2 = st.columns([1, 1])
        with c1:
            with st.form("ot_form", clear_on_submit=True):
                o_date = st.date_input("Target Date ", value=target_date)
                o_name_dd = st.selectbox("Permanent Personnel", ["-- Select --"] + all_names, key="ot_personnel")
                o_name_wi = st.text_input("OR Write-In Name", placeholder="e.g., A1C Snuffy", key="ot_wi")
                o_type = st.selectbox("OT Type", ["Voluntary", "Mandatory", "Guard Personnel On-Duty"])
                o_24h = st.checkbox("Full 24h Shift (0700-0700)", value=False, key="o_24")
                time_col3, time_col4 = st.columns(2)
                o_start = time_col3.text_input("Start Time (e.g., 1500)", "1500", key="o_s")
                o_end = time_col4.text_input("End Time (e.g., 0700)", "0700", key="o_e")

                if st.form_submit_button("Save OT", type="primary"):
                    final_name = o_name_wi.strip() if o_name_wi.strip() != "" else o_name_dd
                    if final_name == "-- Select --":
                        st.error("Please select a person or write one in!")
                    else:
                        if o_24h:
                            o_start, o_end, o_hours = "0700", "0700", 24.0
                        else:
                            o_hours = calc_hours(o_start, o_end)

                        o_dt_str = o_date.strftime("%Y-%m-%d")
                        de_ot_conflicts = []
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            de_ot_conflicts = find_overlapping_entries(c, "Overtime_Log", o_dt_str, final_name, o_start, o_end, o_hours)
                            if not de_ot_conflicts:
                                c.execute(
                                    "INSERT INTO Overtime_Log (Target_Date, Name, OT_Type, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s)",
                                    (o_dt_str, final_name, o_type, o_start, o_end, o_hours)
                                )
                                mark_past_dates_for_resync(c, [o_dt_str])
                                log_audit_event(c, "Overtime Logged", o_dt_str, f"Logged {o_type} for {final_name} ({o_start}-{o_end}, {o_hours}h)")
                                conn.commit()
                        finally:
                            conn.close()
                        if de_ot_conflicts:
                            st.error(f"⚠️ Duplicate / Overlapping Overtime blocked for {final_name} on {o_dt_str}: {', '.join(de_ot_conflicts)}")
                        else:
                            st.success(f"Logged OT for {final_name}.")
                            time.sleep(0.4)
                            st.rerun()

    # ----------------------------------------
    # TAB 3: SHIFT TRADES
    # ----------------------------------------
    with de_tabs[2]:
        st.markdown("#### 🔀 Enter Shift Trade")
        c1, c2 = st.columns([1, 1])
        with c1:
            with st.form("trade_form", clear_on_submit=True):
                st.markdown("**Person 1**")
                t_name1 = st.selectbox("Name", all_names, key="t_n1")
                t_date1 = st.date_input("Original Scheduled Date", value=target_date, key="t_d1")
                st.divider()
                st.markdown("**Person 2**")
                t_name2 = st.selectbox("Name", all_names, key="t_n2")
                t_date2 = st.date_input("Original Scheduled Date", value=target_date, key="t_d2")
                st.divider()
                t_24h = st.checkbox("Full 24h Trade (0700-0700)", value=True, key="t_24")
                time_col5, time_col6 = st.columns(2)
                t_start = time_col5.text_input("Start Time", "0700", key="t_s")
                t_end = time_col6.text_input("End Time", "0700", key="t_e")

                if st.form_submit_button("Save Trade", type="primary"):
                    if t_name1 == t_name2:
                        st.error("Personnel cannot trade with themselves!")
                    else:
                        if t_24h:
                            t_start, t_end, t_hours = "0700", "0700", 24.0
                        else:
                            t_hours = calc_hours(t_start, t_end)

                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute(
                                "INSERT INTO Shift_Trades_V3 (Date_1, Name_1, Date_2, Name_2, Start_Time, End_Time, Total_Hours) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (t_date1.strftime("%Y-%m-%d"), t_name1, t_date2.strftime("%Y-%m-%d"), t_name2, t_start, t_end, t_hours)
                            )
                            log_audit_event(
                                c,
                                "Shift Trade Logged",
                                f"{t_date1.strftime('%Y-%m-%d')} / {t_date2.strftime('%Y-%m-%d')}",
                                f"Trade: {t_name1} ({t_date1.strftime('%Y-%m-%d')}) <-> {t_name2} ({t_date2.strftime('%Y-%m-%d')}) ({t_start}-{t_end}, {t_hours}h)"
                            )
                            mark_past_dates_for_resync(c, [t_date1.strftime("%Y-%m-%d"), t_date2.strftime("%Y-%m-%d")])
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"Logged Trade: {t_name1} and {t_name2}.")
                        time.sleep(0.4)
                        st.rerun()

    # ----------------------------------------
    # TAB 4: PRIMARY SHIFT ROSTER
    # ----------------------------------------
    with de_tabs[3]:
        st.markdown("#### 🚒 Primary Shift Roster (`Personnel`)")
        st.caption("Seniority 1-10 are reserved for Officers. Firefighters (11+) are automatically sorted and shifted up based on Hire Date and 4-Digit Tie Breaker (lower wins).")

        display_df = all_personnel_df.copy()
        pending_tr_map = {}
        if not shift_transfers_df.empty:
            for _, pt in shift_transfers_df[shift_transfers_df['applied'] == False].iterrows():
                pt_n = str(pt['name']).strip()
                tag = f"➔ {pt['new_shift']} ({pt['effective_date']})"
                pending_tr_map[pt_n] = (pending_tr_map[pt_n] + ", " + tag) if pt_n in pending_tr_map else tag
        display_df['pending_transfer'] = display_df['name'].map(pending_tr_map).fillna('')
        if 'seat_restriction' in display_df.columns:
            display_df['seat_restriction'] = display_df['seat_restriction'].apply(format_restriction_summary)
        display_cols = [
            'seniority', 'name', 'shift', 'pending_transfer', 'start_date', 'schedule', 'admin_24h_day',
            'seat_restriction', 'restriction_note',
            'hire_date', 'tie_breaker', 'core_manning', 'staffs_trucks',
            'emr', 'emt', 'paramedic',
            'officer_1', 'officer_2', 'officer_3', 'officer_4',
            'inspector', 'inspector_2', 'inspector_3',
            'instructor', 'instructor_2', 'instructor_3'
        ]
        for c_name in display_cols:
            if c_name not in display_df.columns:
                display_df[c_name] = None

        display_df = display_df[display_cols].sort_values(by='seniority').reset_index(drop=True)
        st.dataframe(display_df, use_container_width=True, hide_index=True, height=320)

        with st.expander("🔄 Sync / Import Certifications & Hire Dates from Spreadsheet"):
            sync_c1, sync_c2 = st.columns(2)
            with sync_c1:
                st.markdown("**Built-In Master Certifications Sheet (37 Personnel)**")
                st.caption("Automatically syncs Hire Dates, OHEMS (EMR/EMT/Paramedic), Inspector 1–3, Instructor 1–3, and Officer 1–4 for all matching personnel.")
                if st.button("🔄 Re-Sync from Built-In Master Sheet", type="secondary", use_container_width=True):
                    conn = get_db_connection()
                    try:
                        cnt = sync_personnel_certifications(conn, MASTER_CERT_DATA)
                        log_audit_event(conn, "Certifications Synced", station_today_str, f"Re-synced {cnt} personnel records from built-in Master Sheet")
                        conn.commit()
                    finally:
                        conn.close()
                    recalculate_ff_seniority()
                    st.success(f"✅ Synced certifications & hire dates for {cnt} personnel records and recalculated seniority!")
                    time.sleep(0.4)
                    st.rerun()
            with sync_c2:
                st.markdown("**Upload Updated Certifications Excel File (`.xlsx`)**")
                cert_upload = st.file_uploader("Upload Certifications Sheet", type=["xlsx"], key="cert_xlsx_upload", label_visibility="collapsed")
                if cert_upload is not None:
                    if st.button("📥 Import Uploaded Certifications Sheet", type="primary", use_container_width=True):
                        try:
                            up_df = pd.read_excel(cert_upload)
                            up_records = []
                            for _, r in up_df.iterrows():
                                first = str(r.get('firstName', '')).strip()
                                last = str(r.get('lastName', '')).strip()
                                if not last or last.lower() == 'nan':
                                    continue
                                hd = r.get('hireDate')
                                if isinstance(hd, (datetime.datetime, datetime.date, pd.Timestamp)):
                                    hire_str = hd.strftime("%Y-%m-%d")
                                else:
                                    hire_str = None
                                ohems = str(r.get('ohems', '')).strip() if pd.notna(r.get('ohems')) else ""
                                def _is_one(v):
                                    try:
                                        return bool(pd.notna(v) and float(v) == 1.0)
                                    except Exception:
                                        return False
                                up_records.append({
                                    "first_name": first,
                                    "last_name": last,
                                    "hire_date": hire_str,
                                    "emr": ohems.upper() == "EMR",
                                    "emt": ohems.upper() == "EMT",
                                    "paramedic": ohems.upper() == "PARAMEDIC",
                                    "inspector_1": _is_one(r.get('Inspector 1')),
                                    "inspector_2": _is_one(r.get('Inspector 2')),
                                    "inspector_3": _is_one(r.get('Inspector 3')),
                                    "instructor_1": _is_one(r.get('Instructor 1')),
                                    "instructor_2": _is_one(r.get('Instructor 2')),
                                    "instructor_3": _is_one(r.get('Instructor 3')),
                                    "officer_1": _is_one(r.get('Officer 1')),
                                    "officer_2": _is_one(r.get('Officer 2')),
                                    "officer_3": _is_one(r.get('Officer 3')),
                                    "officer_4": _is_one(r.get('Officer 4')),
                                })
                            conn = get_db_connection()
                            try:
                                cnt = sync_personnel_certifications(conn, up_records)
                                log_audit_event(conn, "Certifications Imported", station_today_str, f"Imported and synced {cnt} personnel records from uploaded Excel sheet")
                                conn.commit()
                            finally:
                                conn.close()
                            recalculate_ff_seniority()
                            st.success(f"✅ Imported and synced {cnt} personnel records from uploaded sheet!")
                            time.sleep(0.4)
                            st.rerun()
                        except Exception as up_err:
                            st.error(f"Error importing sheet: {up_err}")

        st.divider()
        col_add, col_edit = st.columns(2)

        with col_add:
            st.markdown("##### ➕ Add New Personnel")
            with st.form("add_personnel_form", clear_on_submit=True):
                a_name = st.text_input("Name (Last Name)")
                h_col1, h_col2 = st.columns(2)
                a_hire = h_col1.date_input(
                    "Hire Date / Seniority Date",
                    value=get_station_today(),
                    min_value=datetime.date(1990, 1, 1),
                    max_value=get_station_today() + datetime.timedelta(days=730)
                )
                a_tie = h_col2.number_input(
                    "Tie Breaker (4-Digit, Lower Wins)",
                    min_value=0,
                    max_value=9999,
                    value=9999,
                    step=1,
                    help="4-digit number used to break seniority ties when Hire Dates are identical. Lower number wins."
                )
                a_use_start_dt = st.checkbox(
                    "🆕 Set Future Scheduling Start Date (New Hire)",
                    value=False,
                    help="Check this for new hires starting on a future date. They will NOT be scheduled on rosters or counted in manning before this date."
                )
                a_start_dt = st.date_input(
                    "Scheduling Start Date (First Day on Shift)",
                    value=get_station_today(),
                    min_value=datetime.date(2020, 1, 1),
                    max_value=get_station_today() + datetime.timedelta(days=730),
                    help="Used when the checkbox above is checked (or automatically if Hire Date is in the future)."
                )
                a_shift = st.selectbox("Shift", ["A", "B", "C", "ADMIN"])
                a_sched = st.selectbox("Schedule", ["Structural", "Admin"])
                a_admin_day = st.selectbox("Admin 24h Weekday (if Admin Schedule)", ADMIN_DAY_OPTIONS)

                st.markdown("<br>", unsafe_allow_html=True)
                a_core = st.checkbox("Counts Towards Minimum Manning (Core)", value=False, help="Uncheck this for recruits or non-riding Admin so they do not count towards the 9-person minimum.")
                a_staffs = st.checkbox("Eligible to Staff Apparatus / Trucks", value=True, help="Uncheck this for personnel (such as the Fire Chief) who are on the roster and can hold an Admin PIN, but never staff apparatus.")
                a_blocked_seats = render_seat_eligibility_checkboxes("add_elig", set())
                a_rest_note = st.text_input("Restriction / Eligibility Note (Optional)", placeholder="e.g., New hire — backseat only until signed off")

                st.markdown("**Certifications**")
                c1, c2, c3, c4 = st.columns(4)
                a_off1 = c1.checkbox("Officer 1")
                a_off2 = c1.checkbox("Officer 2")
                a_off3 = c1.checkbox("Officer 3")
                a_off4 = c1.checkbox("Officer 4")

                a_insp = c2.checkbox("Inspector 1")
                a_insp2 = c2.checkbox("Inspector 2")
                a_insp3 = c2.checkbox("Inspector 3")

                a_inst = c3.checkbox("Instructor 1")
                a_inst2 = c3.checkbox("Instructor 2")
                a_inst3 = c3.checkbox("Instructor 3")

                a_emr = c4.checkbox("EMR")
                a_emt = c4.checkbox("EMT")
                a_med = c4.checkbox("Paramedic")

                if st.form_submit_button("Add Personnel", type="primary"):
                    if not a_name.strip():
                        st.error("Name is required.")
                    else:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            if a_use_start_dt:
                                final_start_str = a_start_dt.strftime("%Y-%m-%d")
                            elif a_hire > get_station_today():
                                final_start_str = a_hire.strftime("%Y-%m-%d")
                            else:
                                final_start_str = ""
                            c.execute(
                                """INSERT INTO Personnel (
                                    Name, Seniority, Core_Manning, Schedule, Shift,
                                    Officer_1, Officer_2, Officer_3, Officer_4,
                                    Inspector, Inspector_2, Inspector_3,
                                    Instructor, Instructor_2, Instructor_3,
                                    EMR, EMT, Paramedic,
                                    Hire_Date, Tie_Breaker, Admin_24h_Day, Staffs_Trucks,
                                    Seat_Restriction, Restriction_Note, Start_Date
                                ) VALUES (%s, 999, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                (
                                    a_name.strip(), a_core, a_sched, a_shift,
                                    a_off1, a_off2, a_off3, a_off4,
                                    a_insp, a_insp2, a_insp3,
                                    a_inst, a_inst2, a_inst3,
                                    a_emr, a_emt, a_med,
                                    a_hire.strftime("%Y-%m-%d"), int(a_tie), a_admin_day, a_staffs,
                                    encode_blocked_seats(a_blocked_seats), (a_rest_note.strip() if a_blocked_seats else ""), final_start_str
                                )
                            )
                            start_note = f", Start Date: {final_start_str}" if final_start_str else ""
                            log_audit_event(c, "Personnel Added", station_today_str, f"Added {a_name.strip()} (Shift: {a_shift}, Sched: {a_sched}, Hire: {a_hire.strftime('%Y-%m-%d')}, Tie: {int(a_tie)}{start_note})")
                            conn.commit()
                        finally:
                            conn.close()

                        recalculate_ff_seniority()
                        st.success(f"{a_name} added successfully! Seniority auto-adjusted.")
                        time.sleep(0.4)
                        st.rerun()

        with col_edit:
            st.markdown("##### ✏️ Edit or Remove Personnel")

            @_ui_fragment
            def _render_edit_personnel_panel():
                p_sorted_edit = all_personnel_df.sort_values(by=['name', 'shift', 'id']).reset_index(drop=True)
                name_counts_edit = p_sorted_edit['name'].value_counts().to_dict()
                edit_id_options = [None]
                edit_id_labels = {None: "-- Select --"}
                for _, p_erow in p_sorted_edit.iterrows():
                    pid_val = int(p_erow['id'])
                    p_nm = str(p_erow['name'])
                    p_sh = str(p_erow.get('shift', ''))
                    lbl = f"{p_nm} ({p_sh}-Shift | ID #{pid_val})" if name_counts_edit.get(p_nm, 0) > 1 else p_nm
                    edit_id_options.append(pid_val)
                    edit_id_labels[pid_val] = lbl

                selected_edit_id = st.selectbox(
                    "Select Personnel to Edit",
                    options=edit_id_options,
                    format_func=lambda x: edit_id_labels.get(x, "-- Select --")
                )

                if selected_edit_id is not None:
                    target_data = all_personnel_df[all_personnel_df['id'] == selected_edit_id].iloc[0]
                    edit_target = str(target_data['name'])

                    try:
                        curr_hire = datetime.datetime.strptime(str(target_data.get('hire_date', '2020-01-01')), "%Y-%m-%d").date()
                    except Exception:
                        curr_hire = datetime.date(2020, 1, 1)

                    if curr_hire < datetime.date(1990, 1, 1):
                        min_hire_dt = curr_hire
                    else:
                        min_hire_dt = datetime.date(1990, 1, 1)

                    try:
                        curr_tie = int(target_data.get('tie_breaker', 9999))
                        if curr_tie < 0 or curr_tie > 9999:
                            curr_tie = 9999
                    except Exception:
                        curr_tie = 9999

                    curr_admin_day = str(target_data.get('admin_24h_day', 'None') or 'None')
                    if curr_admin_day not in ADMIN_DAY_OPTIONS:
                        curr_admin_day = 'None'

                    with st.form("edit_personnel_form"):
                        e_sen = st.number_input("Seniority Number (1-10 for Officers)", min_value=1, value=int(target_data['seniority']), help="Leave firefighters >10 alone. The system will auto-sort them.")
                        eh_col1, eh_col2 = st.columns(2)
                        e_hire = eh_col1.date_input(
                            "Hire Date",
                            value=curr_hire,
                            min_value=min_hire_dt,
                            max_value=get_station_today() + datetime.timedelta(days=730)
                        )
                        e_tie = eh_col2.number_input(
                            "Tie Breaker (4-Digit, Lower Wins)",
                            min_value=0,
                            max_value=9999,
                            value=curr_tie,
                            step=1,
                            help="4-digit number used to break seniority ties when Hire Dates are identical. Lower number wins."
                        )
                        curr_start_str = str(target_data.get('start_date', '') or '').strip()
                        has_curr_start = bool(curr_start_str and len(curr_start_str) >= 10)
                        try:
                            curr_start_dt = datetime.datetime.strptime(curr_start_str[:10], "%Y-%m-%d").date() if has_curr_start else get_station_today()
                        except Exception:
                            curr_start_dt = get_station_today()
                        e_use_start_dt = st.checkbox(
                            "🆕 Restrict Scheduling Until Start Date",
                            value=has_curr_start,
                            help="Uncheck to clear the scheduling start date restriction."
                        )
                        e_start_dt = st.date_input(
                            "Scheduling Start Date (First Day on Shift)",
                            value=curr_start_dt,
                            min_value=min(datetime.date(2020, 1, 1), curr_start_dt),
                            max_value=get_station_today() + datetime.timedelta(days=730)
                        )
                        e_shift = st.selectbox("Current Shift (Immediate Change)", ["A", "B", "C", "ADMIN"], index=["A", "B", "C", "ADMIN"].index(target_data['shift']))
                        e_sched = st.selectbox("Schedule", ["Structural", "Admin"], index=["Structural", "Admin"].index(target_data['schedule']))
                        e_admin_day = st.selectbox("Admin 24h Weekday (if Admin Schedule)", ADMIN_DAY_OPTIONS, index=ADMIN_DAY_OPTIONS.index(curr_admin_day))

                        st.markdown("<br>", unsafe_allow_html=True)
                        e_core = st.checkbox("Counts Towards Minimum Manning (Core)", value=bool(target_data.get('core_manning', True)))
                        e_staffs = st.checkbox("Eligible to Staff Apparatus / Trucks", value=bool(target_data.get('staffs_trucks', True)), help="Uncheck this for personnel (such as the Fire Chief) who never staff apparatus.")
                        curr_blocked_edit = parse_blocked_seats(target_data.get('seat_restriction', 'None'))
                        curr_rest_note = str(target_data.get('restriction_note', '') or '').strip()
                        e_blocked_seats = render_seat_eligibility_checkboxes(f"ed_elig_{selected_edit_id}", curr_blocked_edit)
                        e_rest_note = st.text_input("Restriction / Eligibility Note (Optional)", value=curr_rest_note, placeholder="e.g., Remedial driver training", key=f"ed_rnote_{selected_edit_id}")

                        st.markdown("**Certifications**")
                        c1, c2, c3, c4 = st.columns(4)
                        e_off1 = c1.checkbox("Officer 1", value=bool(target_data.get('officer_1', False)))
                        e_off2 = c1.checkbox("Officer 2", value=bool(target_data.get('officer_2', False)))
                        e_off3 = c1.checkbox("Officer 3", value=bool(target_data.get('officer_3', False)))
                        e_off4 = c1.checkbox("Officer 4", value=bool(target_data.get('officer_4', False)))

                        e_insp = c2.checkbox("Inspector 1", value=bool(target_data.get('inspector', False)))
                        e_insp2 = c2.checkbox("Inspector 2", value=bool(target_data.get('inspector_2', False)))
                        e_insp3 = c2.checkbox("Inspector 3", value=bool(target_data.get('inspector_3', False)))

                        e_inst = c3.checkbox("Instructor 1", value=bool(target_data.get('instructor', False)))
                        e_inst2 = c3.checkbox("Instructor 2", value=bool(target_data.get('instructor_2', False)))
                        e_inst3 = c3.checkbox("Instructor 3", value=bool(target_data.get('instructor_3', False)))

                        e_emr = c4.checkbox("EMR", value=bool(target_data.get('emr', False)))
                        e_emt = c4.checkbox("EMT", value=bool(target_data.get('emt', False)))
                        e_med = c4.checkbox("Paramedic", value=bool(target_data.get('paramedic', False)))

                        st.markdown("<br>", unsafe_allow_html=True)
                        btn_col1, btn_col2 = st.columns(2)
                        if btn_col1.form_submit_button("Save Changes", type="primary"):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                final_e_start_str = e_start_dt.strftime("%Y-%m-%d") if e_use_start_dt else ""
                                c.execute(
                                    """UPDATE Personnel SET
                                        Seniority=%s, Shift=%s, Schedule=%s, Core_Manning=%s,
                                        Hire_Date=%s, Tie_Breaker=%s,
                                        Officer_1=%s, Officer_2=%s, Officer_3=%s, Officer_4=%s,
                                        Inspector=%s, Inspector_2=%s, Inspector_3=%s,
                                        Instructor=%s, Instructor_2=%s, Instructor_3=%s,
                                        EMR=%s, EMT=%s, Paramedic=%s,
                                        Admin_24h_Day=%s, Staffs_Trucks=%s,
                                        Seat_Restriction=%s, Restriction_Note=%s, Start_Date=%s
                                    WHERE id=%s""",
                                    (
                                        e_sen, e_shift, e_sched, e_core,
                                        e_hire.strftime("%Y-%m-%d"), int(e_tie),
                                        e_off1, e_off2, e_off3, e_off4,
                                        e_insp, e_insp2, e_insp3,
                                        e_inst, e_inst2, e_inst3,
                                        e_emr, e_emt, e_med,
                                        e_admin_day, e_staffs,
                                        encode_blocked_seats(e_blocked_seats), e_rest_note.strip() if e_blocked_seats else "",
                                        final_e_start_str,
                                        int(selected_edit_id)
                                    )
                                )
                                log_audit_event(c, "Personnel Updated", station_today_str, f"Updated {edit_target} [ID #{selected_edit_id}] (Sen: {e_sen}, Shift: {e_shift}, Sched: {e_sched}, Hire: {e_hire.strftime('%Y-%m-%d')}, Tie: {int(e_tie)})")
                                conn.commit()
                            finally:
                                conn.close()
                            recalculate_ff_seniority()
                            st.success(f"Updated {edit_target}!")
                            time.sleep(0.4)
                            trigger_full_rerun()

                        if btn_col2.form_submit_button("❌ Delete Personnel"):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Personnel WHERE id = %s", (int(selected_edit_id),))
                                remaining_same_name = len(all_personnel_df[(all_personnel_df['name'] == edit_target) & (all_personnel_df['id'] != selected_edit_id)])
                                if remaining_same_name == 0:
                                    c.execute("DELETE FROM Overtime_Buckets WHERE Name = %s", (edit_target,))
                                    c.execute("DELETE FROM Shift_Transfers WHERE Name = %s", (edit_target,))
                                log_audit_event(c, "Personnel Deleted", station_today_str, f"Deleted {edit_target} [ID #{selected_edit_id}] from Personnel")
                                conn.commit()
                            finally:
                                conn.close()
                            recalculate_ff_seniority()
                            st.success(f"Deleted {edit_target} from roster. Firefighters shifted up.")
                            time.sleep(0.4)
                            trigger_full_rerun()

            _render_edit_personnel_panel()

        st.divider()
        st.markdown("#### 🔄 Scheduled Permanent Shift Reassignments (Future Effective Dates)")
        st.caption("Schedule members to permanently move shifts on a specific future date. Before the effective date, they remain on their current shift across the Daily Roster, Rolling Forecast, OT Shortage calculator, and Leave Calendar. On and after the effective date, they automatically move to their new shift (and their Personnel & OT Canvass Shift automatically update once that date arrives).")

        tr_col1, tr_col2 = st.columns([1, 1.25])
        with tr_col1:
            st.markdown("##### 📅 Schedule a Shift Transfer")
            with st.form("schedule_shift_transfer_form", clear_on_submit=True):
                tr_person = st.selectbox("Select Member", all_names, key="tr_person_sel")
                tr_new_shift = st.selectbox("New Permanent Shift", ["A", "B", "C", "ADMIN"], key="tr_new_sh_sel")
                tr_eff_date = st.date_input(
                    "Effective Date",
                    value=get_station_today() + datetime.timedelta(days=1),
                    min_value=datetime.date(2025, 1, 1),
                    max_value=get_station_today() + datetime.timedelta(days=730),
                    key="tr_eff_dt"
                )
                tr_notes = st.text_input("Notes (Optional)", placeholder="e.g., Permanent shift bid / reassignment", key="tr_notes_in")

                if st.form_submit_button("Schedule Permanent Shift Change", type="primary", use_container_width=True):
                    eff_str = tr_eff_date.strftime("%Y-%m-%d")
                    # Determine what shift they are on the day BEFORE the effective date
                    prev_day_str = (tr_eff_date - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
                    old_sh, old_sc = get_effective_assignment_on_date(tr_person, prev_day_str)
                    new_sc = "Admin" if tr_new_shift == "ADMIN" else "Structural"

                    if old_sh == tr_new_shift:
                        st.error(f"{tr_person} is already assigned to {tr_new_shift}-Shift on {prev_day_str}. Choose a different target shift.")
                    else:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            is_immediate = (eff_str <= station_today_str)
                            # Replace any existing unapplied transfer for the same person on the exact same date
                            c.execute(
                                "DELETE FROM Shift_Transfers WHERE Name = %s AND Effective_Date = %s AND Applied = FALSE",
                                (tr_person, eff_str)
                            )
                            c.execute(
                                """INSERT INTO Shift_Transfers
                                   (Name, Old_Shift, New_Shift, Old_Schedule, New_Schedule, Effective_Date, Applied, Notes, Created_By, Created_At)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                (
                                    tr_person, old_sh, tr_new_shift, old_sc, new_sc,
                                    eff_str, is_immediate, tr_notes.strip(), current_admin_name, get_station_timestamp_str()
                                )
                            )
                            if is_immediate:
                                c.execute(
                                    "UPDATE Personnel SET Shift = %s, Schedule = %s WHERE Name = %s",
                                    (tr_new_shift, new_sc, tr_person)
                                )
                                if tr_new_shift in ("A", "B", "C"):
                                    c.execute(
                                        "UPDATE Overtime_Buckets SET Shift = %s WHERE Name = %s",
                                        (tr_new_shift, tr_person)
                                    )
                            log_audit_event(
                                c,
                                "Shift Transfer Scheduled",
                                eff_str,
                                f"Scheduled {tr_person}: {old_sh}-Shift ➔ {tr_new_shift}-Shift effective {eff_str}" + (f" ({tr_notes.strip()})" if tr_notes.strip() else "")
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"✅ Scheduled {tr_person} to move from {old_sh}-Shift to {tr_new_shift}-Shift effective {eff_str}!")
                        time.sleep(0.4)
                        st.rerun()

        with tr_col2:
            st.markdown("##### 📋 Upcoming Scheduled Shift Transfers")
            pending_trs = shift_transfers_df[shift_transfers_df['applied'] == False] if not shift_transfers_df.empty else pd.DataFrame()
            applied_trs = shift_transfers_df[shift_transfers_df['applied'] == True] if not shift_transfers_df.empty else pd.DataFrame()

            if pending_trs.empty:
                st.info("No upcoming shift transfers scheduled.")
            else:
                for _, pt in pending_trs.iterrows():
                    with st.container(border=True):
                        tc_a, tc_b = st.columns([4.5, 1.2])
                        note_str = f"  \n📝 *{pt['notes']}*" if str(pt.get('notes', '') or '').strip() else ""
                        tc_a.markdown(
                            f"🔄 **{pt['name']}**: `{pt['old_shift']}-Shift` ➔ `{pt['new_shift']}-Shift`  \n"
                            f"📅 Effective: **{pt['effective_date']}**{note_str}"
                        )
                        if tc_b.button("🗑️ Cancel", key=f"del_pend_tr_{pt['id']}", use_container_width=True):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Shift_Transfers WHERE id = %s", (int(pt['id']),))
                                log_audit_event(c, "Shift Transfer Cancelled", str(pt['effective_date']), f"Cancelled scheduled transfer for {pt['name']} ({pt['old_shift']} ➔ {pt['new_shift']})")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

            if not applied_trs.empty:
                with st.expander(f"📜 Completed / Historical Shift Transfers ({len(applied_trs)})"):
                    for _, at in applied_trs.sort_values(by='effective_date', ascending=False).iterrows():
                        hc1, hc2 = st.columns([4.5, 1])
                        hc1.markdown(f"✅ **{at['name']}**: `{at['old_shift']}` ➔ `{at['new_shift']}` *(Effective {at['effective_date']})*")
                        if hc2.button("🗑️", key=f"del_hist_tr_{at['id']}", use_container_width=True, help="Remove historical transfer record"):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Shift_Transfers WHERE id = %s", (int(at['id']),))
                                log_audit_event(c, "Shift Transfer Record Deleted", str(at['effective_date']), f"Removed historical transfer record for {at['name']}")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

    # ----------------------------------------
    # TAB 5: OVERTIME BUCKETS
    # ----------------------------------------
    with de_tabs[4]:
        st.markdown("#### ⏱️ Overtime Canvass List (`Overtime_Buckets`)")
        st.caption("Controls the Overtime Roster tab. Update Shift or Contact status ('Yes' / 'No') when personnel transfer shifts or join the OT list.")

        _raw_ot_b, _ = load_ot_buckets_and_archives_cached()
        raw_ot_buckets = _raw_ot_b.copy()
        raw_ot_buckets.columns = [c.lower() for c in raw_ot_buckets.columns]

        edit_ot_df = raw_ot_buckets[['seniority', 'name', 'shift', 'current_hours', 'contact']].sort_values(by='seniority').reset_index(drop=True)
        ot_grid_height = (len(edit_ot_df) * 35) + 80

        updated_ot_df = st.data_editor(
            edit_ot_df,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            height=ot_grid_height,
            key="editor_ot_buckets",
            column_config={
                "seniority": st.column_config.NumberColumn("OT Seniority", min_value=1, max_value=200, step=1, required=True, default=28),
                "name": st.column_config.TextColumn("Full Name", required=True),
                "shift": st.column_config.SelectboxColumn("Shift", options=["A", "B", "C"], required=True, default="A"),
                "current_hours": st.column_config.NumberColumn("Current Hours", min_value=0.0, step=0.5, format="%.2f", required=True, default=0.0),
                "contact": st.column_config.SelectboxColumn("Contact", options=["Yes", "No"], required=True, default="Yes")
            }
        )

        if st.button("💾 Save Overtime List Changes", type="primary", use_container_width=True):
            clean_ot = updated_ot_df.dropna(subset=['name']).copy()
            clean_ot['name'] = clean_ot['name'].astype(str).str.strip()
            clean_ot = clean_ot[clean_ot['name'] != ""]
            clean_ot = clean_ot.drop_duplicates(subset=['name'], keep='first')
            clean_ot['seniority'] = pd.to_numeric(clean_ot['seniority'], errors='coerce').fillna(99).astype(int)
            clean_ot['shift'] = clean_ot['shift'].fillna("A")
            clean_ot['current_hours'] = pd.to_numeric(clean_ot['current_hours'], errors='coerce').fillna(0.0).astype(float)
            clean_ot['contact'] = clean_ot['contact'].fillna("Yes")

            conn = get_db_connection()
            c = conn.cursor()
            try:
                active_names = clean_ot['name'].tolist()
                if active_names:
                    c.execute("DELETE FROM Overtime_Buckets WHERE Name != ALL(%s)", (active_names,))
                else:
                    c.execute("DELETE FROM Overtime_Buckets")

                ot_records = [
                    (r['name'], int(r['seniority']), r['shift'], float(r['current_hours']), r['contact'])
                    for _, r in clean_ot.iterrows()
                ]
                if ot_records:
                    c.executemany(
                        """INSERT INTO Overtime_Buckets (Name, Seniority, Shift, Current_Hours, Contact)
                           VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (Name) DO UPDATE SET
                               Seniority = EXCLUDED.Seniority,
                               Shift = EXCLUDED.Shift,
                               Current_Hours = EXCLUDED.Current_Hours,
                               Contact = EXCLUDED.Contact""",
                        ot_records
                    )
                log_audit_event(c, "OT Canvass List Edited", station_today_str, f"Saved manual updates to Overtime Canvass List ({len(ot_records)} personnel)")
                conn.commit()
                st.success("✅ Overtime Canvass List updated!")
                time.sleep(0.4)
                st.rerun()
            except Exception as e:
                conn.rollback()
                st.error(f"Error saving Overtime List: {e}")
            finally:
                conn.close()

    # ----------------------------------------
    # TAB 6: APPARATUS STATUS (DATE-AWARE OOS TRACKING)
    # ----------------------------------------
    with de_tabs[5]:
        st.markdown("#### 🚒 Date-Aware Apparatus Status Management")
        st.caption(
            f"Apparatus Out-of-Service (OOS) status is **date-bounded** so placing a rig OOS today never alters completed historical rosters/seat stats, "
            f"and scheduled maintenance windows apply only to their active dates. *(Viewing target date: **{target_date_str}**)*"
        )

        status_opts = ["In Service", "OOS - Regular Maintenance", "OOS - Repairs", "OOS - Other"]
        app_c1, app_c2 = st.columns([1.15, 1])

        with app_c1:
            st.markdown(f"##### 🚦 Quick Fleet Status (Effective `{target_date_str}` Onward)")
            for rig in default_rig_names:
                curr_stat = app_status_dict.get(rig, "In Service")
                curr_idx = status_opts.index(curr_stat) if curr_stat in status_opts else 0
                new_stat = st.selectbox(rig, status_opts, index=curr_idx, key=f"app_{rig}_{target_date_str}")
                if new_stat != curr_stat:
                    conn = get_db_connection()
                    try:
                        c = conn.cursor()
                        now_ts = get_station_timestamp_str()
                        if new_stat == "In Service":
                            # Close any open/overlapping OOS log window as ending the day before target_date_str
                            prev_day_str = (target_date - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
                            c.execute(
                                "DELETE FROM Apparatus_OOS_Log WHERE Rig_Name = %s AND Start_Date >= %s AND (End_Date IS NULL OR End_Date = '' OR End_Date >= %s)",
                                (rig, target_date_str, target_date_str)
                            )
                            c.execute(
                                "UPDATE Apparatus_OOS_Log SET End_Date = %s WHERE Rig_Name = %s AND Start_Date < %s AND (End_Date IS NULL OR End_Date = '' OR End_Date >= %s)",
                                (prev_day_str, rig, target_date_str, target_date_str)
                            )
                            if target_date_str <= station_today_str:
                                c.execute("UPDATE Apparatus SET Status = 'In Service', OOS_Start_Date = '', OOS_End_Date = '' WHERE Rig_Name = %s", (rig,))
                            else:
                                c.execute(
                                    "UPDATE Apparatus SET OOS_End_Date = %s WHERE Rig_Name = %s AND Status != 'In Service' AND (OOS_End_Date IS NULL OR OOS_End_Date = '' OR OOS_End_Date >= %s)",
                                    (prev_day_str, rig, target_date_str)
                                )
                        else:
                            # Close any prior open OOS window and open a date-bounded OOS window starting target_date_str
                            prev_day_str = (target_date - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
                            c.execute(
                                "UPDATE Apparatus_OOS_Log SET End_Date = %s WHERE Rig_Name = %s AND Start_Date < %s AND (End_Date IS NULL OR End_Date = '')",
                                (prev_day_str, rig, target_date_str)
                            )
                            c.execute(
                                "DELETE FROM Apparatus_OOS_Log WHERE Rig_Name = %s AND Start_Date = %s AND (End_Date IS NULL OR End_Date = '')",
                                (rig, target_date_str)
                            )
                            c.execute(
                                "INSERT INTO Apparatus_OOS_Log (Rig_Name, Status, Start_Date, End_Date, Notes, Created_By, Created_At) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (rig, new_stat, target_date_str, "", "Updated via Quick Fleet Status", current_admin_name, now_ts)
                            )
                            if target_date_str <= station_today_str:
                                c.execute(
                                    "UPDATE Apparatus SET Status = %s, OOS_Start_Date = %s, OOS_End_Date = '' WHERE Rig_Name = %s",
                                    (new_stat, target_date_str, rig)
                                )
                        mark_past_dates_for_resync(c, [target_date_str])
                        log_audit_event(c, "Apparatus Status Changed", target_date_str, f"{rig} changed from '{curr_stat}' to '{new_stat}' (effective {target_date_str})")
                        conn.commit()
                    finally:
                        conn.close()
                    st.rerun()

        with app_c2:
            st.markdown("##### 📅 Schedule Bounded OOS Window")
            with st.form("sched_app_oos_window_form", clear_on_submit=True):
                oos_rig_sel = st.selectbox("Apparatus", all_known_rigs, key="oos_win_rig")
                oos_stat_sel = st.selectbox("OOS Reason", status_opts[1:], key="oos_win_stat")
                ow_c1, ow_c2 = st.columns(2)
                oos_s_dt = ow_c1.date_input("Start Date", value=target_date, key="oos_win_s")
                oos_has_end = st.checkbox("Set Return-to-Service End Date", value=True, key="oos_win_has_e")
                oos_e_dt = ow_c2.date_input("End Date (Inclusive)", value=target_date, key="oos_win_e")
                oos_notes = st.text_input("Maintenance / Repair Note (Optional)", placeholder="e.g., Annual pump test / valve repair")
                if st.form_submit_button("Save OOS Window", type="primary", use_container_width=True):
                    s_str = oos_s_dt.strftime("%Y-%m-%d")
                    e_str = oos_e_dt.strftime("%Y-%m-%d") if oos_has_end else ""
                    if e_str and e_str < s_str:
                        st.error("End Date cannot be earlier than Start Date.")
                    else:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            now_ts = get_station_timestamp_str()
                            c.execute(
                                "INSERT INTO Apparatus_OOS_Log (Rig_Name, Status, Start_Date, End_Date, Notes, Created_By, Created_At) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (oos_rig_sel, oos_stat_sel, s_str, e_str, oos_notes.strip(), current_admin_name, now_ts)
                            )
                            if s_str <= station_today_str and (not e_str or e_str >= station_today_str):
                                c.execute(
                                    "UPDATE Apparatus SET Status = %s, OOS_Start_Date = %s, OOS_End_Date = %s WHERE Rig_Name = %s",
                                    (oos_stat_sel, s_str, e_str, oos_rig_sel)
                                )
                            span_lbl = f"{s_str} to {e_str}" if e_str else f"{s_str} (Open-Ended)"
                            mark_past_dates_for_resync(c, [s_str])
                            log_audit_event(c, "Apparatus OOS Window Logged", s_str, f"{oos_rig_sel}: {oos_stat_sel} ({span_lbl}) {oos_notes.strip()}")
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"Saved OOS window for {oos_rig_sel} ({span_lbl})!")
                        time.sleep(0.4)
                        st.rerun()

            st.divider()
            st.markdown("##### ➕ Temporary / Event Rigs")
            with st.form("add_temp_rig"):
                t_rig = st.text_input("Temporary Rig Name (e.g., Air Show Engine)")
                if st.form_submit_button("Add Rig", type="primary", use_container_width=True):
                    if t_rig.strip():
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute("INSERT INTO Apparatus (Rig_Name, Status) VALUES (%s, %s) ON CONFLICT DO NOTHING", (t_rig.strip(), "In Service"))
                            log_audit_event(c, "Apparatus Added", target_date_str, f"Added temporary rig: {t_rig.strip()}")
                            conn.commit()
                        finally:
                            conn.close()
                        st.rerun()

            if temp_rigs:
                st.markdown("**Active Temporary Rigs**")
                for tr in temp_rigs:
                    tc1, tc2 = st.columns([3, 1])
                    tc1.write(f"🚒 {tr}")
                    if tc2.button("Remove", key=f"rem_{tr}"):
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute("DELETE FROM Apparatus WHERE Rig_Name = %s", (tr,))
                            c.execute("DELETE FROM Apparatus_OOS_Log WHERE Rig_Name = %s", (tr,))
                            log_audit_event(c, "Apparatus Removed", target_date_str, f"Removed temporary rig: {tr}")
                            conn.commit()
                        finally:
                            conn.close()
                        st.rerun()

        st.divider()
        st.markdown("##### 📜 Active & Historical Apparatus OOS Windows")
        if app_oos_log_df.empty:
            st.info("No Apparatus OOS windows recorded.")
        else:
            for _, oos_r in app_oos_log_df.head(25).iterrows():
                with st.container(border=True):
                    oc1, oc2 = st.columns([5, 1])
                    e_lbl = oos_r['end_date'] if str(oos_r.get('end_date', '') or '').strip() else "Open / Until Returned"
                    n_lbl = f" — *{oos_r['notes']}*" if str(oos_r.get('notes', '') or '').strip() else ""
                    oc1.markdown(f"🔧 **{oos_r['rig_name']}** | `{oos_r['status']}` | **{oos_r['start_date']}** ➔ **{e_lbl}**{n_lbl}")
                    if oc2.button("🗑️ Delete", key=f"del_oos_log_{oos_r['id']}", use_container_width=True):
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute("DELETE FROM Apparatus_OOS_Log WHERE id = %s", (int(oos_r['id']),))
                            # If no remaining active OOS log covers today for this rig, reset Apparatus table row to In Service
                            c.execute(
                                "SELECT COUNT(*) FROM Apparatus_OOS_Log WHERE Rig_Name = %s AND Start_Date <= %s AND (End_Date IS NULL OR End_Date = '' OR End_Date >= %s)",
                                (oos_r['rig_name'], station_today_str, station_today_str)
                            )
                            if c.fetchone()[0] == 0:
                                c.execute("UPDATE Apparatus SET Status = 'In Service', OOS_Start_Date = '', OOS_End_Date = '' WHERE Rig_Name = %s", (oos_r['rig_name'],))
                            mark_past_dates_for_resync(c, [str(oos_r['start_date'])])
                            log_audit_event(c, "Apparatus OOS Window Deleted", str(oos_r['start_date']), f"Deleted OOS window for {oos_r['rig_name']} ({oos_r['start_date']} -> {e_lbl})")
                            conn.commit()
                        finally:
                            conn.close()
                        st.rerun()

    # ----------------------------------------
    # TAB 7: RECURRING REMINDERS
    # ----------------------------------------
    with de_tabs[6]:
        st.markdown("#### 🔔 Recurring Reminders & Scheduled Checks")
        st.caption("Configure recurring station checks and reminders (e.g., 1st of the month vehicle mileage & engine hours, SCBA airpack inspections, weekly checks). Active reminders automatically appear on the Daily Roster and Printed Roster on their scheduled dates.")

        rem_col1, rem_col2 = st.columns([1, 1.3])
        with rem_col1:
            st.markdown("##### ➕ Add New Recurring Reminder")
            with st.form("add_recurring_reminder_form", clear_on_submit=True):
                r_title = st.text_input("Reminder / Check Title", placeholder="e.g., Vehicle Mileage & Engine Hours, Check Airpacks...")
                r_rule = st.selectbox(
                    "Recurrence Schedule",
                    [
                        "Monthly (Day of Month)",
                        "Monthly on 1st, 2nd & 3rd (All 3 Shifts)",
                        "Weekly (Day of Week)",
                        "Monthly (1st Weekday of Month)",
                        "Every Shift (Daily)"
                    ]
                )
                rc_1, rc_2 = st.columns(2)
                r_day_val = rc_1.number_input("Day of Month (1–31)", min_value=1, max_value=31, value=1, step=1, help="Used when 'Monthly (Day of Month)' is selected (e.g. 1 = 1st of every month).")
                r_weekday_val = rc_2.selectbox("Weekday (if Weekly / 1st Weekday)", WEEKDAY_NAMES, index=0)

                r_section = st.selectbox("Where to Display on Daily Roster", ["Station Details", "Events & Training"])
                r_assigned = st.text_input("Assigned To", value="All On-Duty Crew", placeholder="e.g., All Drivers, All On-Duty Crew, Rescue Crew Chief...")

                if st.form_submit_button("Save Recurring Reminder", type="primary", use_container_width=True):
                    if not r_title.strip():
                        st.error("Please enter a title for the recurring reminder.")
                    else:
                        conn = get_db_connection()
                        try:
                            c = conn.cursor()
                            c.execute(
                                """INSERT INTO Recurring_Reminders
                                   (Title, Rule_Type, Day_Val, Weekday_Val, Display_Section, Assigned_To, Active, Created_By)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                                (r_title.strip(), r_rule, int(r_day_val), r_weekday_val, r_section, r_assigned.strip() or "All On-Duty Crew", True, current_admin_name)
                            )
                            log_audit_event(c, "Recurring Reminder Added", station_today_str, f"Added recurring reminder: '{r_title.strip()}' ({r_rule})")
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(f"Added recurring reminder: {r_title.strip()}!")
                        time.sleep(0.4)
                        st.rerun()

        with rem_col2:
            st.markdown("##### 📋 Configured Recurring Reminders")
            if recurring_reminders_df.empty:
                st.info("No recurring reminders configured yet.")
            else:
                for _, rem in recurring_reminders_df.iterrows():
                    with st.container(border=True):
                        rc_a, rc_b, rc_c = st.columns([4.2, 1.2, 1])
                        r_active = bool(rem.get('active', True))
                        status_badge = "🟢 Active" if r_active else "⚪ Paused"
                        rtype = str(rem.get('rule_type', ''))
                        if rtype == "Monthly (Day of Month)":
                            sched_desc = f"Monthly on Day **{int(rem.get('day_val', 1))}**"
                        elif rtype == "Monthly on 1st, 2nd & 3rd (All 3 Shifts)":
                            sched_desc = "Monthly on **Days 1, 2 & 3** (Each Shift)"
                        elif rtype == "Weekly (Day of Week)":
                            sched_desc = f"Every **{rem.get('weekday_val', 'Monday')}**"
                        elif rtype == "Monthly (1st Weekday of Month)":
                            sched_desc = f"1st **{rem.get('weekday_val', 'Monday')}** of Month"
                        else:
                            sched_desc = "Every Shift (Daily)"

                        rc_a.markdown(
                            f"🔔 **{rem['title']}** &nbsp; `[{status_badge}]`  \n"
                            f"<span style='font-size:0.88em; color:#555;'>📅 {sched_desc} &nbsp;|&nbsp; 📌 Shows in: <b>{rem.get('display_section', 'Station Details')}</b> &nbsp;|&nbsp; 👤 {rem.get('assigned_to', 'All On-Duty Crew')}</span>",
                            unsafe_allow_html=True
                        )
                        toggle_lbl = "⏸️ Pause" if r_active else "▶️ Enable"
                        if rc_b.button(toggle_lbl, key=f"tog_rem_{rem['id']}", use_container_width=True):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("UPDATE Recurring_Reminders SET Active = %s WHERE id = %s", (not r_active, rem['id']))
                                log_audit_event(c, "Recurring Reminder Updated", station_today_str, f"Toggled '{rem['title']}' to {'Active' if not r_active else 'Paused'}")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

                        if rc_c.button("🗑️", key=f"del_rem_{rem['id']}", use_container_width=True):
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("DELETE FROM Recurring_Reminders WHERE id = %s", (rem['id'],))
                                log_audit_event(c, "Recurring Reminder Deleted", station_today_str, f"Deleted recurring reminder: '{rem['title']}'")
                                conn.commit()
                            finally:
                                conn.close()
                            st.rerun()

    # ----------------------------------------
    # TAB 8: DATABASE BACKUPS
    # ----------------------------------------
    with de_tabs[7]:
        st.subheader("💾 Database Backups & Disaster Recovery")
        st.markdown("Download a full snapshot of all active tables, or restore the database from a previously downloaded snapshot.")

        bak_col1, bak_col2 = st.columns(2)

        with bak_col1:
            st.markdown("#### 📤 Export Backup")
            st.caption("Creates an Excel workbook containing a complete snapshot of every database table.")

            if st.button("Generate Backup File", use_container_width=True):
                conn = get_db_connection()
                try:
                    table_queries = {
                        "Personnel": "SELECT id, name, seniority, core_manning, staffs_trucks, seat_restriction, restriction_note, start_date, schedule, shift, emr, emt, paramedic, officer_1, officer_2, officer_3, officer_4, inspector, inspector_2, inspector_3, instructor, instructor_2, instructor_3, hire_date, tie_breaker, admin_24h_day FROM Personnel",
                        "Overtime_Buckets": "SELECT name, seniority, shift, current_hours, contact FROM Overtime_Buckets",
                        "Leave_Ledger": "SELECT id, target_date, name, leave_type, start_time, end_time, total_hours FROM Leave_Ledger",
                        "Overtime_Log": "SELECT id, target_date, name, ot_type, start_time, end_time, total_hours FROM Overtime_Log",
                        "Shift_Trades_V3": "SELECT id, date_1, name_1, date_2, name_2, start_time, end_time, total_hours FROM Shift_Trades_V3",
                        "Position_Log": "SELECT id, target_date, name, position, hours FROM Position_Log",
                        "OT_Archive": "SELECT id, archive_stamp, notes, name, start_hours, hours_applied, status FROM OT_Archive",
                        "ARO_Watch": "SELECT id, target_date, watch_period, name FROM ARO_Watch",
                        "Manual_Overrides": "SELECT id, target_date, name, seat, period FROM Manual_Overrides",
                        "Station_Events": "SELECT id, target_date, event_type, description, start_time, end_time, instructor FROM Station_Events",
                        "Apparatus": "SELECT Rig_Name, Status, OOS_Start_Date, OOS_End_Date FROM Apparatus",
                        "Apparatus_OOS_Log": "SELECT id, Rig_Name, Status, Start_Date, End_Date, Notes, Created_By, Created_At FROM Apparatus_OOS_Log",
                        "Admin_Users": "SELECT Admin_Name, Pin_Code, Role, Active, Created_At FROM Admin_Users",
                        "Audit_Log": "SELECT id, Timestamp_ET, Admin_Name, Action_Type, Target_Date, Details FROM Audit_Log",
                        "Daily_Notes": "SELECT Target_Date, Notes_Text, Updated_By, Updated_At FROM Daily_Notes",
                        "Extra_Station_Details": "SELECT id, Target_Date, Task, Assigned_To, Created_By FROM Extra_Station_Details",
                        "Recurring_Reminders": "SELECT id, Title, Rule_Type, Day_Val, Weekday_Val, Display_Section, Assigned_To, Active, Created_By FROM Recurring_Reminders",
                        "Shift_Transfers": "SELECT id, Name, Old_Shift, New_Shift, Old_Schedule, New_Schedule, Effective_Date, Applied, Notes, Created_By, Created_At FROM Shift_Transfers"
                    }

                    output = io.BytesIO()
                    with pd.ExcelWriter(output, engine='openpyxl') as writer:
                        for t_name, q in table_queries.items():
                            df = pd.read_sql(q, conn)
                            df.to_excel(writer, sheet_name=t_name, index=False)
                finally:
                    conn.close()

                snap_time = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
                st.download_button(
                    label=f"⬇️ Download Snapshot ({snap_time}.xlsx)",
                    data=output.getvalue(),
                    file_name=f"RFD_Roster_Backup_{snap_time}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    type="primary",
                    use_container_width=True
                )

        with bak_col2:
            st.markdown("#### 📥 Restore from Backup")
            st.caption("Upload a verified snapshot file to completely reset the database to that moment in time.")

            uploaded_backup = st.file_uploader("Upload Backup Excel File", type=["xlsx"], key="restore_file")

            if uploaded_backup is not None:
                if not is_full_admin:
                    st.error("🔒 Only Full Admins are permitted to overwrite and restore the entire database.")
                else:
                    st.warning("⚠️ Restoring will overwrite all current data with the contents of this file.")
                    if st.button("🚨 Overwrite & Restore Database", type="primary", use_container_width=True):
                        try:
                            excel_file = pd.ExcelFile(uploaded_backup)

                            core_sheets = [
                                "Personnel", "Overtime_Buckets", "Leave_Ledger",
                                "Overtime_Log", "Shift_Trades_V3", "Position_Log",
                                "OT_Archive", "ARO_Watch", "Manual_Overrides"
                            ]

                            missing_core = [s for s in core_sheets if s not in excel_file.sheet_names]
                            if missing_core:
                                st.error(f"Invalid backup file! Missing required sheets: {', '.join(missing_core)}")
                            else:
                                conn = get_db_connection()
                                c = conn.cursor()

                                all_possible_sheets = core_sheets + ["Station_Events", "Apparatus", "Apparatus_OOS_Log", "Admin_Users", "Audit_Log", "Daily_Notes", "Extra_Station_Details", "Recurring_Reminders", "Shift_Transfers"]

                                for t in reversed(all_possible_sheets):
                                    if t in excel_file.sheet_names:
                                        c.execute(f"DELETE FROM {t};")

                                for t in all_possible_sheets:
                                    if t in excel_file.sheet_names:
                                        df = pd.read_excel(excel_file, sheet_name=t)
                                        df = df.where(pd.notnull(df), None)

                                        if not df.empty:
                                            cols = list(df.columns)
                                            col_str = ", ".join(cols)
                                            val_placeholders = ", ".join(["%s"] * len(cols))
                                            query = f"INSERT INTO {t} ({col_str}) VALUES ({val_placeholders})"

                                            records = [tuple(row) for row in df.to_numpy()]
                                            c.executemany(query, records)

                                        if "id" in [col.lower() for col in df.columns] or t == "Personnel":
                                            c.execute(f"SELECT setval(pg_get_serial_sequence('{t.lower()}', 'id'), coalesce(max(id), 1), max(id) IS NOT null) FROM {t};")

                                # If restoring a pre-v20 backup that lacks Apparatus_OOS_Log, clear stale OOS windows and sync from restored Apparatus sheet
                                if "Apparatus_OOS_Log" not in excel_file.sheet_names:
                                    c.execute("DELETE FROM Apparatus_OOS_Log;")
                                    c.execute("SELECT Rig_Name, Status, OOS_Start_Date, OOS_End_Date FROM Apparatus WHERE Status != 'In Service'")
                                    now_res_ts = get_station_timestamp_str()
                                    for r_nm, r_st, r_sd, r_ed in c.fetchall():
                                        eff_sd = str(r_sd or "").strip() or station_today_str
                                        eff_ed = str(r_ed or "").strip()
                                        c.execute(
                                            "INSERT INTO Apparatus_OOS_Log (Rig_Name, Status, Start_Date, End_Date, Notes, Created_By, Created_At) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                            (r_nm, r_st, eff_sd, eff_ed, "Synced from restored backup", current_admin_name, now_res_ts)
                                        )

                                # Ensure any plaintext PINs in a restored legacy Admin_Users sheet are hashed immediately
                                c.execute("SELECT Admin_Name, Pin_Code FROM Admin_Users")
                                for adm_n, raw_p in c.fetchall():
                                    if raw_p and not is_hashed_pin(raw_p):
                                        c.execute("UPDATE Admin_Users SET Pin_Code = %s WHERE Admin_Name = %s", (hash_pin(raw_p), adm_n))

                                log_audit_event(c, "Database Restored", station_today_str, f"Restored database from backup file: {uploaded_backup.name}")
                                conn.commit()
                                conn.close()
                                st.success("✅ Database successfully restored to snapshot state!")
                                time.sleep(0.4)
                                st.rerun()
                        except Exception as e:
                            if 'conn' in locals() and conn:
                                conn.rollback()
                                conn.close()
                            st.error(f"Restore failed: {e}")


# ==========================================
# PAGE 7: AUDIT LOG & ADMIN PIN MANAGEMENT
# ==========================================
elif selected_page == "🛡️ Audit & Admin PINs" and is_admin:
    st.subheader("🛡️ Activity Audit Log & Admin Access Control")
    st.caption(f"Logged in as **{current_admin_name}** ({current_admin_role}). Every change made across A-Shift, B-Shift, C-Shift, and Admin is automatically stamped with the user's name and Eastern Time.")

    audit_tabs = st.tabs(["📜 Activity Audit Log", "🔑 Manage Admin PINs & Passwords"])

    # ----------------------------------------
    # TAB 1: ACTIVITY AUDIT LOG
    # ----------------------------------------
    with audit_tabs[0]:
        @_ui_fragment
        def _render_audit_log_panel():
            audit_df = load_audit_log_cached().copy()
            if audit_df.empty:
                st.info("No admin changes have been logged yet. As soon as any admin locks a seat, enters leave/OT/trades, or updates settings, the activity will appear here.")
                return

            audit_df.columns = [c.lower() for c in audit_df.columns]

            today_prefix = station_today_str
            actions_today_df = audit_df[audit_df['timestamp_et'].astype(str).str.startswith(today_prefix)]
            unique_admins_all = sorted(audit_df['admin_name'].dropna().unique().tolist())
            unique_actions_all = sorted(audit_df['action_type'].dropna().unique().tolist())
            latest_actor = audit_df.iloc[0]['admin_name']
            latest_time = audit_df.iloc[0]['timestamp_et']

            m_c1, m_c2, m_c3, m_c4 = st.columns(4)
            m_c1.metric("Total Logged Changes", len(audit_df))
            m_c2.metric("Changes Today", len(actions_today_df))
            m_c3.metric("Active Admins Recorded", len(unique_admins_all))
            m_c4.metric("Most Recent Edit By", latest_actor, delta=latest_time, delta_color="off")

            st.divider()

            f_c1, f_c2, f_c3, f_c4 = st.columns([1.5, 1.5, 2, 1])
            with f_c1:
                sel_admin = st.selectbox("Filter by Admin / Officer", ["All Admins"] + unique_admins_all)
            with f_c2:
                sel_action = st.selectbox("Filter by Action Category", ["All Actions"] + unique_actions_all)
            with f_c3:
                search_kw = st.text_input("Search Shift Date or Details", placeholder="e.g., 2026-10-28, Elswick, E-221...")
            with f_c4:
                row_limit = st.selectbox("Show Rows", [100, 250, 500, "All"], index=0)

            filtered_audit = audit_df.copy()
            if sel_admin != "All Admins":
                filtered_audit = filtered_audit[filtered_audit['admin_name'] == sel_admin]
            if sel_action != "All Actions":
                filtered_audit = filtered_audit[filtered_audit['action_type'] == sel_action]
            if search_kw.strip():
                kw = search_kw.strip().lower()
                mask = (
                    filtered_audit['target_date'].astype(str).str.lower().str.contains(kw, na=False) |
                    filtered_audit['details'].astype(str).str.lower().str.contains(kw, na=False) |
                    filtered_audit['admin_name'].astype(str).str.lower().str.contains(kw, na=False) |
                    filtered_audit['action_type'].astype(str).str.lower().str.contains(kw, na=False)
                )
                filtered_audit = filtered_audit[mask]

            if row_limit != "All":
                filtered_audit_disp = filtered_audit.head(int(row_limit)).copy()
            else:
                filtered_audit_disp = filtered_audit.copy()

            filtered_audit_disp.rename(
                columns={
                    "timestamp_et": "Timestamp (ET)",
                    "admin_name": "Admin / Officer",
                    "action_type": "Action Category",
                    "target_date": "Target Shift Date",
                    "details": "Change Details"
                },
                inplace=True
            )

            st.dataframe(
                filtered_audit_disp[["Timestamp (ET)", "Admin / Officer", "Action Category", "Target Shift Date", "Change Details"]],
                use_container_width=True,
                hide_index=True,
                height=min(650, max(220, (len(filtered_audit_disp) * 35) + 45))
            )

            exp_col1, exp_col2 = st.columns([8, 2])
            with exp_col2:
                audit_excel_buf = io.BytesIO()
                with pd.ExcelWriter(audit_excel_buf, engine='openpyxl') as writer:
                    filtered_audit_disp[["Timestamp (ET)", "Admin / Officer", "Action Category", "Target Shift Date", "Change Details"]].to_excel(
                        writer, sheet_name="Audit_Log", index=False
                    )
                st.download_button(
                    "⬇️ Export Audit Log (.xlsx)",
                    data=audit_excel_buf.getvalue(),
                    file_name=f"RFD_Audit_Log_{station_today_str}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )

        _render_audit_log_panel()

    # ----------------------------------------
    # TAB 2: MANAGE ADMIN PINS & PASSWORDS
    # ----------------------------------------
    with audit_tabs[1]:
        if not is_full_admin:
            st.markdown("#### 🔒 Update My PIN / Password")
            st.info(f"You are logged in as **{current_admin_name}** (`{current_admin_role}`). You can update your personal PIN/Password below. Creating or managing other admin accounts requires a `Full Admin` account.")

            with st.form("self_change_pin_form", clear_on_submit=True):
                new_self_pin = st.text_input("New PIN or Password", type="password")
                confirm_self_pin = st.text_input("Confirm New PIN or Password", type="password")
                if st.form_submit_button("Update My PIN", type="primary"):
                    p1 = new_self_pin.strip()
                    p2 = confirm_self_pin.strip()
                    if len(p1) < 4:
                        st.error("PIN / Password must be at least 4 characters.")
                    elif p1 != p2:
                        st.error("PINs do not match.")
                    else:
                        other_pins = admin_users_df[admin_users_df['admin_name'] != current_admin_name]['pin_code'].astype(str).str.strip().tolist()
                        secret_pins = ([ADMIN_PIN] if (ADMIN_PIN and current_admin_name != "Lambert (Master)") else [])
                        if isinstance(st.secrets.get("ADMIN_PINS"), dict):
                            secret_pins.extend([str(v) for k, v in st.secrets["ADMIN_PINS"].items() if str(k) != current_admin_name])
                        if pin_already_in_use(p1, other_pins + secret_pins):
                            st.error("That PIN is already in use by another admin. Please choose a unique PIN.")
                        else:
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                c.execute("UPDATE Admin_Users SET Pin_Code = %s WHERE Admin_Name = %s", (hash_pin(p1), current_admin_name))
                                log_audit_event(c, "Admin PIN Updated", station_today_str, f"{current_admin_name} updated their own PIN/password (PBKDF2 hashed)")
                                conn.commit()
                            finally:
                                conn.close()
                            st.success("✅ Your PIN has been securely hashed and updated!")
                            time.sleep(0.4)
                            st.rerun()
        else:
            st.markdown("#### 🔑 Configured Admin Accounts (`Admin_Users`)")
            st.caption("Issue individual PINs or passwords to Chief Officers, Captains, Lieutenants, Acting Officers, and Roster Editors (practicing Station Captains) across all 3 shifts. All PINs are stored as salted PBKDF2-SHA256 hashes (never plaintext).")

            disp_admins = admin_users_df[['admin_name', 'role', 'active', 'pin_code', 'created_at']].copy() if not admin_users_df.empty else pd.DataFrame(columns=['admin_name', 'role', 'active', 'pin_code', 'created_at'])
            if not disp_admins.empty:
                disp_admins['pin_code'] = disp_admins['pin_code'].astype(str).apply(
                    lambda x: "🔒 PBKDF2-SHA256 Hashed" if is_hashed_pin(x) else "⚠️ Legacy (Auto-hashes on next load)"
                )
                disp_admins.rename(
                    columns={
                        "admin_name": "Admin / Officer Name",
                        "role": "Access Role",
                        "active": "Active",
                        "pin_code": "Credential Security",
                        "created_at": "Created / Updated (ET)"
                    },
                    inplace=True
                )
                st.dataframe(disp_admins, use_container_width=True, hide_index=True)

            st.divider()
            adm_col1, adm_col2 = st.columns(2)

            with adm_col1:
                st.markdown("##### ➕ Issue New Individual PIN / Password")
                with st.form("add_admin_user_form", clear_on_submit=True):
                    pick_person = st.selectbox("Select from Personnel Roster (Optional)", ["-- Custom Name / Title --"] + all_names)
                    custom_admin_name = st.text_input("OR Enter Display Name / Rank (e.g., Capt. Slonaker, Lt. Roach)", placeholder="Leave blank if selecting from dropdown above")
                    new_pin_code = st.text_input("Assign Individual PIN or Password", type="password", placeholder="4+ digit PIN or password")
                    new_role = st.selectbox(
                        "Permission Level",
                        ["Shift Officer", "Roster Editor", "Full Admin"],
                        help="Roster Editor: Can only lock/unlock seats, change positions (including ARO watches & manual overrides), and add/edit Daily Shift Notes on the Daily Roster. Shift Officer: Full operational access across rosters, leave, OT, trades, events, personnel, and apparatus. Full Admin: Everything plus Admin PIN management and DB backup restores."
                    )

                    if st.form_submit_button("Create Admin Access", type="primary"):
                        final_admin_name = custom_admin_name.strip() if custom_admin_name.strip() else (pick_person if pick_person != "-- Custom Name / Title --" else "")
                        clean_new_pin = new_pin_code.strip()
                        existing_names_lower = [str(n).lower() for n in admin_users_df['admin_name'].tolist()] if not admin_users_df.empty else []
                        existing_pins = [str(p).strip() for p in admin_users_df['pin_code'].tolist()] if not admin_users_df.empty else []
                        if ADMIN_PIN:
                            existing_pins.append(ADMIN_PIN)
                        if isinstance(st.secrets.get("ADMIN_PINS"), dict):
                            existing_pins.extend([str(v) for v in st.secrets["ADMIN_PINS"].values()])

                        if not final_admin_name:
                            st.error("Please select a person from the dropdown or enter a display name.")
                        elif len(clean_new_pin) < 4:
                            st.error("PIN / Password must be at least 4 characters.")
                        elif final_admin_name.lower() in existing_names_lower:
                            st.error(f"An admin account for '{final_admin_name}' already exists. Use the Edit panel on the right to update their PIN.")
                        elif pin_already_in_use(clean_new_pin, existing_pins):
                            st.error("That PIN / Password is already assigned to another admin! Each admin must have a unique PIN so the system knows who is logged in.")
                        else:
                            conn = get_db_connection()
                            try:
                                c = conn.cursor()
                                now_ts = get_station_timestamp_str()
                                c.execute(
                                    "INSERT INTO Admin_Users (Admin_Name, Pin_Code, Role, Active, Created_At) VALUES (%s, %s, %s, %s, %s)",
                                    (final_admin_name, hash_pin(clean_new_pin), new_role, True, now_ts)
                                )
                                log_audit_event(c, "Admin Access Created", station_today_str, f"Issued individual hashed PIN for {final_admin_name} (Role: {new_role})")
                                conn.commit()
                            finally:
                                conn.close()
                            st.success(f"✅ Issued individual hashed PIN for **{final_admin_name}** ({new_role})!")
                            time.sleep(0.4)
                            st.rerun()

            with adm_col2:
                st.markdown("##### ✏️ Edit, Reset PIN, Deactivate, or Remove Admin")
                existing_admin_list = admin_users_df['admin_name'].tolist() if not admin_users_df.empty else []
                sel_edit_admin = st.selectbox("Select Admin Account", ["-- Select --"] + existing_admin_list)

                if sel_edit_admin != "-- Select --":
                    adm_row = admin_users_df[admin_users_df['admin_name'] == sel_edit_admin].iloc[0]
                    curr_adm_pin_stored = str(adm_row['pin_code'])
                    curr_adm_role = str(adm_row.get('role', 'Shift Officer') or 'Shift Officer')
                    curr_adm_active = bool(adm_row.get('active', True))
                    role_opts = ["Shift Officer", "Roster Editor", "Full Admin"]

                    with st.form("edit_admin_user_form", clear_on_submit=False):
                        upd_pin = st.text_input(
                            "Reset PIN / Password (Leave blank to keep current PIN)",
                            value="",
                            type="password",
                            placeholder="Leave blank to keep existing hashed PIN"
                        )
                        upd_role = st.selectbox("Permission Level", role_opts, index=role_opts.index(curr_adm_role) if curr_adm_role in role_opts else 0)
                        upd_active = st.checkbox("Account Active (Uncheck to temporarily revoke access)", value=curr_adm_active)

                        b_c1, b_c2 = st.columns(2)
                        if b_c1.form_submit_button("Save Admin Changes", type="primary"):
                            clean_upd_pin = upd_pin.strip()
                            other_pins = admin_users_df[admin_users_df['admin_name'] != sel_edit_admin]['pin_code'].astype(str).str.strip().tolist()
                            if ADMIN_PIN and sel_edit_admin != "Lambert (Master)":
                                other_pins.append(ADMIN_PIN)
                            if isinstance(st.secrets.get("ADMIN_PINS"), dict):
                                other_pins.extend([str(v) for k, v in st.secrets["ADMIN_PINS"].items() if str(k) != sel_edit_admin])

                            if clean_upd_pin and len(clean_upd_pin) < 4:
                                st.error("New PIN / Password must be at least 4 characters.")
                            elif clean_upd_pin and pin_already_in_use(clean_upd_pin, other_pins):
                                st.error("That PIN / Password is already assigned to another admin! Each admin must have a unique PIN.")
                            else:
                                final_pin_to_save = hash_pin(clean_upd_pin) if clean_upd_pin else (
                                    curr_adm_pin_stored if is_hashed_pin(curr_adm_pin_stored) else hash_pin(curr_adm_pin_stored)
                                )
                                conn = get_db_connection()
                                try:
                                    c = conn.cursor()
                                    c.execute(
                                        "UPDATE Admin_Users SET Pin_Code = %s, Role = %s, Active = %s, Created_At = %s WHERE Admin_Name = %s",
                                        (final_pin_to_save, upd_role, upd_active, get_station_timestamp_str(), sel_edit_admin)
                                    )
                                    status_lbl = "Active" if upd_active else "Inactive"
                                    pin_note = ", PIN reset" if clean_upd_pin else ""
                                    log_audit_event(c, "Admin Access Updated", station_today_str, f"Updated admin {sel_edit_admin} (Role: {upd_role}, Status: {status_lbl}{pin_note})")
                                    conn.commit()
                                finally:
                                    conn.close()
                                st.success(f"✅ Updated **{sel_edit_admin}**!")
                                time.sleep(0.4)
                                st.rerun()

                        if b_c2.form_submit_button("🗑️ Delete Admin"):
                            if len(existing_admin_list) <= 1:
                                st.error("Cannot delete the last remaining admin account!")
                            else:
                                conn = get_db_connection()
                                try:
                                    c = conn.cursor()
                                    c.execute("DELETE FROM Admin_Users WHERE Admin_Name = %s", (sel_edit_admin,))
                                    log_audit_event(c, "Admin Access Deleted", station_today_str, f"Deleted admin account: {sel_edit_admin}")
                                    conn.commit()
                                finally:
                                    conn.close()
                                if st.session_state.get("auth_admin_name") == sel_edit_admin:
                                    st.session_state.auth_admin_name = None
                                    st.session_state.auth_admin_role = "Viewer"
                                    st.session_state.auth_source = None
                                st.success(f"Removed admin account **{sel_edit_admin}**.")
                                time.sleep(0.4)
                                st.rerun()
