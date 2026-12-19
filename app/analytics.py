from datetime import datetime
from typing import List, Dict, Any
from zoneinfo import ZoneInfo

import pandas as pd


KL_TZ = ZoneInfo("Asia/Kuala_Lumpur")


class AnalyticsEngine:
    def __init__(self):
        pass

    def load_data(self, items: List[Dict[str, Any]]) -> pd.DataFrame:
        if not items:
            return pd.DataFrame()
        df = pd.DataFrame(items)

        # Backwards-compatible default columns for legacy records
        if 'owner' not in df.columns:
            df['owner'] = '未指定'
        else:
            df['owner'] = df['owner'].fillna('未指定').replace('', '未指定')

        if 'currency' not in df.columns:
            df['currency'] = 'MYR'
        else:
            df['currency'] = df['currency'].fillna('MYR').replace('', 'MYR')

        if 'maturity_instruction' not in df.columns:
            df['maturity_instruction'] = '未定'
        else:
            df['maturity_instruction'] = df['maturity_instruction'].fillna('未定').replace('', '未定')

        if 'placement_date' not in df.columns:
            df['placement_date'] = ''
        else:
            df['placement_date'] = df['placement_date'].fillna('')

        if 'notes' not in df.columns:
            df['notes'] = ''
        else:
            df['notes'] = df['notes'].fillna('')

        # Convert numeric types
        if 'principal_amount' in df.columns:
            df['principal_amount'] = pd.to_numeric(df['principal_amount'], errors='coerce')
        if 'interest_rate' in df.columns:
            df['interest_rate'] = pd.to_numeric(df['interest_rate'], errors='coerce')

        # Convert dates
        if 'maturity_date' in df.columns:
            df['maturity_date'] = pd.to_datetime(df['maturity_date'], errors='coerce')

        return df

    def calculate_days_to_maturity(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty or 'maturity_date' not in df.columns:
            return df

        today = pd.to_datetime(datetime.now(KL_TZ).date())
        df['days_to_maturity'] = (df['maturity_date'] - today).dt.days
        return df

    def get_portfolio_summary(self, df: pd.DataFrame) -> Dict[str, Any]:
        if df.empty:
            return {
                "total_principal": 0.0,
                "weighted_avg_interest": 0.0,
                "active_deposits": 0,
            }

        total_principal = df['principal_amount'].sum() if 'principal_amount' in df.columns else 0.0

        if total_principal > 0 and 'interest_rate' in df.columns:
            weighted_interest = (df['principal_amount'] * df['interest_rate']).sum()
            weighted_avg = weighted_interest / total_principal
        else:
            weighted_avg = df['interest_rate'].mean() if 'interest_rate' in df.columns else 0.0

        if pd.isna(weighted_avg):
            weighted_avg = 0.0
        if pd.isna(total_principal):
            total_principal = 0.0

        return {
            "total_principal": float(total_principal),
            "weighted_avg_interest": float(weighted_avg),
            "active_deposits": len(df),
        }
