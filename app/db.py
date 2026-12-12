import boto3
from boto3.dynamodb.conditions import Key
import os
import uuid
from typing import List, Dict, Any, Optional

class DynamoDBHandler:
    def __init__(self):
        self.dynamodb = boto3.resource('dynamodb', region_name=os.getenv('AWS_REGION', 'ap-southeast-1'))
        self.table_name = os.getenv('DYNAMODB_TABLE', 'FamilyFixedDeposits')
        self.table = self.dynamodb.Table(self.table_name)

    def mask_account(self, account_str: str) -> str:
        if not account_str:
            return ""
        if len(account_str) <= 4:
            return account_str
        return "*" * 4 + account_str[-4:]

    def add_deposit(self, bank_code: str, account_full: str, principal: float, interest_rate: float, maturity_date: str) -> str:
        deposit_id = str(uuid.uuid4())
        account_tail = self.mask_account(account_full)
        
        item = {
            'deposit_id': deposit_id,
            'status': 'ACTIVE',
            'bank_code': bank_code,
            'account_tail': account_tail,
            'principal_amount': str(principal), # store as string/decimal for dynamodb compatibility usually, but can be Decimal
            'interest_rate': str(interest_rate),
            'maturity_date': maturity_date
        }
        
        self.table.put_item(Item=item)
        return deposit_id

    def _query_all(self, **query_kwargs) -> List[Dict[str, Any]]:
        """Run a query and follow LastEvaluatedKey until every page is read."""
        items = []
        while True:
            response = self.table.query(**query_kwargs)
            items.extend(response.get('Items', []))
            last_key = response.get('LastEvaluatedKey')
            if not last_key:
                return items
            query_kwargs = {**query_kwargs, 'ExclusiveStartKey': last_key}

    def get_all_active_deposits(self) -> List[Dict[str, Any]]:
        """All ACTIVE deposits, sorted by maturity date (GSI query instead of a full-table scan)."""
        return self._query_all(
            IndexName='MaturityDateIndex',
            KeyConditionExpression=Key('status').eq('ACTIVE'),
        )

    def get_active_deposits_maturing_by(self, end_date: str) -> List[Dict[str, Any]]:
        """All ACTIVE deposits with maturity_date <= end_date (includes overdue), across all pages."""
        return self._query_all(
            IndexName='MaturityDateIndex',
            KeyConditionExpression=Key('status').eq('ACTIVE') & Key('maturity_date').lte(end_date),
        )

    def update_status(self, deposit_id: str, current_status: str, new_status: str) -> bool:
        # DynamoDB requires the full primary key (Partition + Sort) to update/delete
        # Since status is the sort key, changing status actually means creating a new item and deleting the old one.
        # Both steps run in one transaction so a failure can never leave the deposit deleted but not re-created.
        old_key = {'deposit_id': deposit_id, 'status': current_status}
        try:
            response = self.table.get_item(Key=old_key)
            if 'Item' not in response:
                return False
            new_item = {**response['Item'], 'status': new_status}
            self.dynamodb.meta.client.transact_write_items(
                TransactItems=[
                    {
                        'Delete': {
                            'TableName': self.table_name,
                            'Key': old_key,
                            'ConditionExpression': 'attribute_exists(deposit_id)',
                        }
                    },
                    {
                        'Put': {
                            'TableName': self.table_name,
                            'Item': new_item,
                            'ConditionExpression': 'attribute_not_exists(deposit_id)',
                        }
                    },
                ]
            )
            return True
        except Exception as e:
            print(f"❌ Error changing status of deposit {deposit_id} ({current_status} -> {new_status}): {e}")
            return False

    def get_deposit_by_id(self, deposit_id: str, status: str = 'ACTIVE') -> Optional[Dict[str, Any]]:
        try:
            response = self.table.get_item(
                Key={
                    'deposit_id': deposit_id,
                    'status': status
                }
            )
            return response.get('Item')
        except Exception as e:
            print(f"Error getting deposit {deposit_id}: {e}")
            return None

    def update_deposit(self, deposit_id: str, updates: Dict[str, Any], status: str = 'ACTIVE') -> bool:
        if not updates:
            return False

        clean_updates = dict(updates)
        if 'account_full' in clean_updates:
            clean_updates['account_tail'] = self.mask_account(clean_updates.pop('account_full'))

        if 'principal_amount' in clean_updates:
            clean_updates['principal_amount'] = str(clean_updates['principal_amount'])
        if 'principal' in clean_updates:
            clean_updates['principal_amount'] = str(clean_updates.pop('principal'))
        if 'interest_rate' in clean_updates:
            clean_updates['interest_rate'] = str(clean_updates['interest_rate'])

        set_clauses = []
        expression_attribute_names = {}
        expression_attribute_values = {}

        for key, value in clean_updates.items():
            attr_name = f"#attr_{key}"
            val_name = f":val_{key}"
            set_clauses.append(f"{attr_name} = {val_name}")
            expression_attribute_names[attr_name] = key
            expression_attribute_values[val_name] = value

        if not set_clauses:
            return False

        update_expression = "SET " + ", ".join(set_clauses)

        try:
            self.table.update_item(
                Key={
                    'deposit_id': deposit_id,
                    'status': status
                },
                UpdateExpression=update_expression,
                # update_item upserts by default; never create a partial record for an unknown id
                ConditionExpression='attribute_exists(deposit_id)',
                ExpressionAttributeNames=expression_attribute_names,
                ExpressionAttributeValues=expression_attribute_values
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
                    'status': status
                }
            )
            return True
        except Exception as e:
            print(f"Error deleting deposit {deposit_id}: {e}")
            return False
