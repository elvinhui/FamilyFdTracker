from datetime import timedelta
import streamlit as st
from db import DynamoDBHandler
from analytics import AnalyticsEngine
from bot_helpers import (
    OWNER_OPTIONS,
    MATURITY_INSTRUCTION_OPTIONS,
    extract_account_tail_digits,
    kl_today,
    validate_field_update,
)

st.set_page_config(page_title="Family FD Tracker", page_icon="🏦", layout="wide")

st.title("🏦 Family Fixed Deposit Tracker")

db = DynamoDBHandler()
engine = AnalyticsEngine()

# --- SIDEBAR: Add New Deposit ---
st.sidebar.header("Add New Deposit")
today_kl = kl_today()
with st.sidebar.form("add_fd_form"):
    owner = st.selectbox("Owner (持有人)", OWNER_OPTIONS, index=0)
    bank_code = st.text_input("Bank Code (e.g., MBB, PBB, CIMB)", max_chars=10)
    account_full = st.text_input("Account Number or Last 4 Digits", help="Only the last 4 digits (****XXXX) will be stored.")
    principal = st.number_input("Principal Amount (RM)", min_value=0.0, step=1000.0, format="%.2f")
    interest_rate = st.number_input("Interest Rate (%)", min_value=0.0, max_value=25.0, step=0.05, format="%.2f")
    placement_date = st.date_input("Placement Date (存入日期)", value=today_kl)
    maturity_date = st.date_input("Maturity Date (到期日)", value=today_kl + timedelta(days=180))
    maturity_instruction = st.selectbox("Maturity Instruction (到期指示)", MATURITY_INSTRUCTION_OPTIONS, index=0)
    notes = st.text_area("Notes (备注)", max_chars=200, placeholder="可选备注，例如促销活动或关联户口")

    submitted = st.form_submit_button("Add Deposit")
    if submitted:
        errors = []
        bank_ok, norm_bank, bank_err = validate_field_update("bank_code", bank_code or "")
        if not bank_ok:
            errors.append(bank_err)
        if not extract_account_tail_digits(account_full):
            errors.append("❌ 账号需包含至少 4 位数字。")
        if principal <= 0:
            errors.append("❌ 本金金额必须大于 0。")
        if interest_rate <= 0 or interest_rate > 25:
            errors.append("❌ 年利率必须在 0% 到 25% 之间 (且大于 0)。")
        if maturity_date <= placement_date:
            errors.append("❌ 到期日必须晚于存入日期。")

        if errors:
            for err in errors:
                st.sidebar.error(err)
        else:
            tenure_months = max(1, round((maturity_date - placement_date).days / 30.4375))
            db.add_deposit(
                bank_code=norm_bank,
                account_full=account_full,
                principal=round(float(principal), 2),
                interest_rate=round(float(interest_rate), 2),
                maturity_date=maturity_date.strftime("%Y-%m-%d"),
                owner=owner,
                placement_date=placement_date.strftime("%Y-%m-%d"),
                tenure_months=tenure_months,
                currency="MYR",
                maturity_instruction=maturity_instruction,
                notes=notes.strip(),
            )
            st.sidebar.success("Deposit added successfully!")

# --- MAIN PAGE: Dashboard ---
st.header("Portfolio Overview")

active_items = db.get_all_active_deposits()
df = engine.load_data(active_items)
df = engine.calculate_days_to_maturity(df)

summary = engine.get_portfolio_summary(df)

# Toggle for sensitive data
show_amounts = st.sidebar.toggle("👁️ Show Amounts", value=False)

col1, col2, col3 = st.columns(3)
col1.metric("Active Deposits", summary['active_deposits'])

if show_amounts:
    col2.metric("Total Principal", f"RM {summary['total_principal']:,.2f}")
else:
    col2.metric("Total Principal", "***")

col3.metric("Weighted Avg Interest", f"{summary['weighted_avg_interest']:.2f}%")

st.subheader("Active Fixed Deposits")
if not df.empty:
    display_df = df[
        [
            'owner',
            'bank_code',
            'account_tail',
            'principal_amount',
            'interest_rate',
            'placement_date',
            'maturity_date',
            'days_to_maturity',
            'maturity_instruction',
            'notes',
        ]
    ].copy()

    display_df = display_df.sort_values(by='days_to_maturity')
    display_df['maturity_date'] = display_df['maturity_date'].dt.strftime('%Y-%m-%d')

    if show_amounts:
        display_df['principal_amount'] = display_df['principal_amount'].apply(
            lambda x: f"RM {x:,.2f}" if x == x else "RM 0.00"
        )
    else:
        display_df['principal_amount'] = "***"

    display_df.columns = [
        'Owner',
        'Bank',
        'Account',
        'Principal (RM)',
        'Interest (%)',
        'Placement Date',
        'Maturity Date',
        'Days Left',
        'Maturity Instruction',
        'Notes',
    ]

    st.dataframe(display_df, use_container_width=True)
else:
    st.info("No active fixed deposits found.")

if st.button("Refresh Data"):
    st.rerun()
