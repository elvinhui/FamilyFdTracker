import os
import uuid
from datetime import datetime
from decimal import Decimal
from typing import List, Dict, Any, Optional
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key


KL_TZ = ZoneInfo("Asia/Kuala_Lumpur")

HEARTBEAT_DEPOSIT_ID = "__SYSTEM_HEARTBEAT__"
HEARTBEAT_STATUS = "SYSTEM"

DEFAULT_OWNER = "未指定"
DEFAULT_CURRENCY = "MYR"
DEFAULT_MATURITY_INSTRUCTION = "未定"

ALLOWED_UPDATE_FIELDS = {
    "bank_code",
    "account_tail",
    "principal_amount",
    "interest_rate",
    "maturity_date",
    "owner",
    "placement_date",
    "tenure_months",
    "currency",
    "maturity_instruction",
    "notes",
    "renewed_from_id",
    "notified_stages",
    "last_overdue_notified_at",
    "snoozed_until",
}


def now_kl_iso() -> str:
    """Return current ISO-8601 timestamp in Asia/Kuala_Lumpur timezone."""
    return datetime.now(KL_TZ).isoformat(timespec="seconds")


def serialize_dynamodb_value(value: Any) -> Dict[str, Any]:
    """Serialize a Python value into DynamoDB AttributeValue format for low-level client calls."""
    if value is None:
        return {"NULL": True}
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, (int, float, Decimal)):
        return {"N": str(value)}
    if isinstance(value, str):
        return {"S": value}
    if isinstance(value, (list, tuple)):
        return {"L": [serialize_dynamodb_value(v) for v in value]}
    if isinstance(value, dict):
        return {"M": {str(k): serialize_dynamodb_value(v) for k, v in value.items()}}
    return {"S": str(value)}


def serialize_dynamodb_item(item: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Serialize a Python dict into a DynamoDB Item map."""
    return {str(k): serialize_dynamodb_value(v) for k, v in item.items() if v is not None}


def normalize_deposit_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """Apply backwards-compatible defaults for legacy DynamoDB records without mutating DB."""
    if not isinstance(item, dict):
        return item
    normalized = dict(item)
    if not normalized.get("owner"):
        normalized["owner"] = DEFAULT_OWNER
    if not normalized.get("currency"):
        normalized["currency"] = DEFAULT_CURRENCY
    if not normalized.get("maturity_instruction"):
        normalized["maturity_instruction"] = DEFAULT_MATURITY_INSTRUCTION
    if "notes" not in normalized or normalized["notes"] is None:
        normalized["notes"] = ""
    if "notified_stages" not in normalized or normalized["notified_stages"] is None:
        normalized["notified_stages"] = []
    return normalized


class DynamoDBHandler:
    def __init__(self):
        self.region = os.getenv('AWS_REGION', 'ap-southeast-1')
        self.dynamodb = boto3.resource('dynamodb', region_name=self.region)
        self.table_name = os.getenv('DYNAMODB_TABLE', 'FamilyFixedDeposits')
        self.table = self.dynamodb.Table(self.table_name)
        self.client = boto3.client('dynamodb', region_name=self.region)

    def mask_account(self, account_str: Optional[str]) -> str:
        if not account_str:
            return ""
        text = str(account_str).strip()
        if not text:
            return ""
        if text.startswith("****") and len(text) == 8:
            return text
        if len(text) <= 4:
            return text
        return "*" * 4 + text[-4:]

    def _build_new_deposit_item(
        self,
        bank_code: str,
        account_full: str,
        principal: float,
        interest_rate: float,
        maturity_date: str,
        owner: Optional[str] = None,
        placement_date: Optional[str] = None,
        tenure_months: Optional[int] = None,
        currency: Optional[str] = None,
        maturity_instruction: Optional[str] = None,
        notes: Optional[str] = None,
        renewed_from_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        deposit_id = str(uuid.uuid4())
        account_tail = self.mask_account(account_full)
        ts = now_kl_iso()

        item: Dict[str, Any] = {
            'deposit_id': deposit_id,
            'status': 'ACTIVE',
            'bank_code': str(bank_code).strip().upper(),
            'account_tail': account_tail,
            'principal_amount': str(principal),
            'interest_rate': str(interest_rate),
            'maturity_date': str(maturity_date).strip(),
            'owner': (owner or "").strip() or DEFAULT_OWNER,
            'currency': (currency or "").strip().upper() or DEFAULT_CURRENCY,
            'maturity_instruction': (maturity_instruction or "").strip() or DEFAULT_MATURITY_INSTRUCTION,
            'notes': (notes or "").strip(),
            'notified_stages': [],
            'created_at': ts,
            'updated_at': ts,
        }

        if placement_date and str(placement_date).strip():
            item['placement_date'] = str(placement_date).strip()
        if tenure_months is not None and str(tenure_months).strip() != "":
            item['tenure_months'] = int(tenure_months)
        if renewed_from_id and str(renewed_from_id).strip():
            item['renewed_from_id'] = str(renewed_from_id).strip()

        return item

    def add_deposit(
        self,
        bank_code: str,
        account_full: str,
        principal: float,
        interest_rate: float,
        maturity_date: str,
        owner: Optional[str] = None,
        placement_date: Optional[str] = None,
        tenure_months: Optional[int] = None,
        currency: Optional[str] = None,
        maturity_instruction: Optional[str] = None,
        notes: Optional[str] = None,
        renewed_from_id: Optional[str] = None,
    ) -> str:
        item = self._build_new_deposit_item(
            bank_code=bank_code,
            account_full=account_full,
            principal=principal,
            interest_rate=interest_rate,
            maturity_date=maturity_date,
            owner=owner,
            placement_date=placement_date,
            tenure_months=tenure_months,
            currency=currency,
            maturity_instruction=maturity_instruction,
            notes=notes,
            renewed_from_id=renewed_from_id,
        )
        self.table.put_item(Item=item)
        return item['deposit_id']

    def get_all_active_deposits(self) -> List[Dict[str, Any]]:
        """Scan all ACTIVE deposits handling DynamoDB LastEvaluatedKey pagination."""
        items: List[Dict[str, Any]] = []
        scan_kwargs: Dict[str, Any] = {
            'FilterExpression': Key('status').eq('ACTIVE')
        }
        while True:
            response = self.table.scan(**scan_kwargs)
            for item in response.get('Items', []):
                if item.get('deposit_id') == HEARTBEAT_DEPOSIT_ID:
                    continue
                items.append(normalize_deposit_item(item))
            last_key = response.get('LastEvaluatedKey')
            if not last_key:
                break
            scan_kwargs['ExclusiveStartKey'] = last_key
        return items

    def get_deposits_by_maturity_date(self, target_date: str) -> List[Dict[str, Any]]:
        """Query ACTIVE deposits by maturity_date handling LastEvaluatedKey pagination."""
        items: List[Dict[str, Any]] = []
        query_kwargs: Dict[str, Any] = {
            'IndexName': 'MaturityDateIndex',
            'KeyConditionExpression': Key('status').eq('ACTIVE') & Key('maturity_date').eq(target_date),
        }
        while True:
            response = self.table.query(**query_kwargs)
            for item in response.get('Items', []):
                items.append(normalize_deposit_item(item))
            last_key = response.get('LastEvaluatedKey')
            if not last_key:
                break
            query_kwargs['ExclusiveStartKey'] = last_key
        return items

    def update_status(self, deposit_id: str, current_status: str, new_status: str) -> bool:
        """
        Atomically transition a deposit's sort key (status) using DynamoDB TransactWriteItems
        so a mid-operation crash cannot lose the record.
        """
        response = self.table.get_item(
            Key={
                'deposit_id': deposit_id,
                'status': current_status,
            }
        )
        if 'Item' not in response:
            return False

        item = dict(response['Item'])
        item['status'] = new_status
        item['updated_at'] = now_kl_iso()

        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        'Delete': {
                            'TableName': self.table_name,
                            'Key': serialize_dynamodb_item({
                                'deposit_id': deposit_id,
                                'status': current_status,
                            }),
                            'ConditionExpression': 'attribute_exists(deposit_id)',
                        }
                    },
                    {
                        'Put': {
                            'TableName': self.table_name,
                            'Item': serialize_dynamodb_item(item),
                            'ConditionExpression': 'attribute_not_exists(deposit_id)',
                        }
                    },
                ]
            )
            return True
        except Exception as e:
            print(f"Error transitioning deposit {deposit_id} status {current_status}->{new_status}: {e}")
            return False

    def renew_deposit(
        self,
        old_deposit_id: str,
        new_interest_rate: float,
        new_maturity_date: str,
        new_placement_date: Optional[str] = None,
        new_tenure_months: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Atomically create a renewed ACTIVE deposit (copying owner/bank/tail/principal/instruction)
        with renewed_from_id pointing to old_deposit_id, and archive the old deposit to CLOSED.
        Returns the newly created deposit dict on success, or None on failure.
        """
        response = self.table.get_item(
            Key={
                'deposit_id': old_deposit_id,
                'status': 'ACTIVE',
            }
        )
        if 'Item' not in response:
            return None

        old_raw = dict(response['Item'])
        old_norm = normalize_deposit_item(old_raw)

        archived_old = dict(old_raw)
        archived_old['status'] = 'CLOSED'
        archived_old['updated_at'] = now_kl_iso()

        placement = new_placement_date or old_norm.get('maturity_date')
        tenure = new_tenure_months if new_tenure_months is not None else old_raw.get('tenure_months')

        new_item = self._build_new_deposit_item(
            bank_code=old_norm.get('bank_code', ''),
            account_full=old_norm.get('account_tail', ''),
            principal=float(old_norm.get('principal_amount', 0.0)),
            interest_rate=float(new_interest_rate),
            maturity_date=new_maturity_date,
            owner=old_norm.get('owner', DEFAULT_OWNER),
            placement_date=placement,
            tenure_months=int(tenure) if tenure is not None and str(tenure).strip() != "" else None,
            currency=old_norm.get('currency', DEFAULT_CURRENCY),
            maturity_instruction=old_norm.get('maturity_instruction', DEFAULT_MATURITY_INSTRUCTION),
            notes=old_norm.get('notes', ''),
            renewed_from_id=old_deposit_id,
        )

        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        'Put': {
                            'TableName': self.table_name,
                            'Item': serialize_dynamodb_item(new_item),
                            'ConditionExpression': 'attribute_not_exists(deposit_id)',
                        }
                    },
                    {
                        'Delete': {
                            'TableName': self.table_name,
                            'Key': serialize_dynamodb_item({
                                'deposit_id': old_deposit_id,
                                'status': 'ACTIVE',
                            }),
                            'ConditionExpression': 'attribute_exists(deposit_id)',
                        }
                    },
                    {
                        'Put': {
                            'TableName': self.table_name,
                            'Item': serialize_dynamodb_item(archived_old),
                            'ConditionExpression': 'attribute_not_exists(deposit_id)',
                        }
                    },
                ]
            )
            return normalize_deposit_item(new_item)
        except Exception as e:
            print(f"Error renewing deposit {old_deposit_id}: {e}")
            return None

    def get_deposit_by_id(self, deposit_id: str, status: str = 'ACTIVE') -> Optional[Dict[str, Any]]:
        try:
            response = self.table.get_item(
                Key={
                    'deposit_id': deposit_id,
                    'status': status,
                }
            )
            item = response.get('Item')
            return normalize_deposit_item(item) if item else None
        except Exception as e:
            print(f"Error getting deposit {deposit_id}: {e}")
            return None

    def update_deposit(self, deposit_id: str, updates: Dict[str, Any], status: str = 'ACTIVE') -> bool:
        if not updates:
            return False

        raw_updates = dict(updates)
        if 'account_full' in raw_updates:
            raw_updates['account_tail'] = self.mask_account(raw_updates.pop('account_full'))
        if 'principal' in raw_updates:
            raw_updates['principal_amount'] = raw_updates.pop('principal')

        # Enforce field whitelist
        clean_updates: Dict[str, Any] = {}
        for key, value in raw_updates.items():
            if key not in ALLOWED_UPDATE_FIELDS:
                continue
            if key in ('principal_amount', 'interest_rate'):
                clean_updates[key] = str(value)
            elif key == 'tenure_months' and value is not None:
                clean_updates[key] = int(value)
            else:
                clean_updates[key] = value

        if not clean_updates:
            return False

        # Always bump updated_at
        clean_updates['updated_at'] = now_kl_iso()

        set_clauses = []
        expression_attribute_names = {}
        expression_attribute_values = {}

        for key, value in clean_updates.items():
            attr_name = f"#attr_{key}"
            val_name = f":val_{key}"
            set_clauses.append(f"{attr_name} = {val_name}")
            expression_attribute_names[attr_name] = key
            expression_attribute_values[val_name] = value

        update_expression = "SET " + ", ".join(set_clauses)

        try:
            self.table.update_item(
                Key={
                    'deposit_id': deposit_id,
                    'status': status,
                },
                UpdateExpression=update_expression,
                ExpressionAttributeNames=expression_attribute_names,
                ExpressionAttributeValues=expression_attribute_values,
            )
            return True
        except Exception as e:
            print(f"Error updating deposit {deposit_id}: {e}")
            return False

    def archive_deposit(self, deposit_id: str, current_status: str = 'ACTIVE') -> bool:
        return self.update_status(deposit_id, current_status, 'CLOSED')

    def delete_deposit(self, deposit_id: str, status: str = 'ACTIVE') -> bool:
        try:
            self.table.delete_item(
                Key={
                    'deposit_id': deposit_id,
                    'status': status,
                }
            )
            return True
        except Exception as e:
            print(f"Error deleting deposit {deposit_id}: {e}")
            return False

    def record_scheduler_heartbeat(
        self,
        timestamp_iso: Optional[str] = None,
        checked_count: int = 0,
        sent_count: int = 0,
    ) -> bool:
        """Persist scheduler heartbeat record in DynamoDB without changing table schema."""
        ts = timestamp_iso or now_kl_iso()
        item = {
            'deposit_id': HEARTBEAT_DEPOSIT_ID,
            'status': HEARTBEAT_STATUS,
            'last_run_at': ts,
            'checked_count': int(checked_count),
            'sent_count': int(sent_count),
        }
        try:
            self.table.put_item(Item=item)
            return True
        except Exception as e:
            print(f"Error recording scheduler heartbeat: {e}")
            return False

    def get_scheduler_heartbeat(self) -> Optional[Dict[str, Any]]:
        """Read latest scheduler heartbeat record from DynamoDB."""
        try:
            response = self.table.get_item(
                Key={
                    'deposit_id': HEARTBEAT_DEPOSIT_ID,
                    'status': HEARTBEAT_STATUS,
                }
            )
            return response.get('Item')
        except Exception as e:
            print(f"Error reading scheduler heartbeat: {e}")
            return None
