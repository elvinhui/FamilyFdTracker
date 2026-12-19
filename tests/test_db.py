import sys
import os
import unittest
from unittest.mock import MagicMock

# Mock boto3 before importing db
mock_boto3 = MagicMock()
mock_dynamodb = MagicMock()
mock_client = MagicMock()
mock_boto3.resource.return_value = mock_dynamodb
mock_boto3.client.return_value = mock_client
sys.modules['boto3'] = mock_boto3
sys.modules['boto3.dynamodb'] = MagicMock()
sys.modules['boto3.dynamodb.conditions'] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from db import DynamoDBHandler, normalize_deposit_item, HEARTBEAT_DEPOSIT_ID, HEARTBEAT_STATUS


class TestDynamoDBHandler(unittest.TestCase):
    def setUp(self):
        self.mock_table = MagicMock()
        self.mock_client = MagicMock()
        mock_dynamodb.Table.return_value = self.mock_table
        mock_boto3.client.return_value = self.mock_client
        self.handler = DynamoDBHandler()
        self.handler.table = self.mock_table
        self.handler.client = self.mock_client

    def test_mask_account(self):
        self.assertEqual(self.handler.mask_account("1234567890"), "****7890")
        self.assertEqual(self.handler.mask_account("****7890"), "****7890")
        self.assertEqual(self.handler.mask_account("1234"), "1234")
        self.assertEqual(self.handler.mask_account(""), "")
        self.assertEqual(self.handler.mask_account(None), "")

    def test_legacy_record_defaults(self):
        legacy = {
            'deposit_id': 'old-1',
            'status': 'ACTIVE',
            'bank_code': 'MBB',
            'principal_amount': '20000',
            'interest_rate': '3.5',
            'maturity_date': '2026-12-31',
        }
        norm = normalize_deposit_item(legacy)
        self.assertEqual(norm['owner'], '未指定')
        self.assertEqual(norm['currency'], 'MYR')
        self.assertEqual(norm['maturity_instruction'], '未定')
        self.assertEqual(norm['notes'], '')
        self.assertEqual(norm['notified_stages'], [])

    def test_get_all_active_deposits_handles_pagination(self):
        self.mock_table.scan.side_effect = [
            {
                'Items': [
                    {'deposit_id': 'dep-1', 'status': 'ACTIVE', 'bank_code': 'MBB'},
                    {'deposit_id': HEARTBEAT_DEPOSIT_ID, 'status': 'ACTIVE'},
                ],
                'LastEvaluatedKey': {'deposit_id': 'dep-1', 'status': 'ACTIVE'},
            },
            {
                'Items': [
                    {'deposit_id': 'dep-2', 'status': 'ACTIVE', 'bank_code': 'PBB'},
                ],
            },
        ]

        items = self.handler.get_all_active_deposits()
        self.assertEqual(len(items), 2)
        self.assertEqual([i['deposit_id'] for i in items], ['dep-1', 'dep-2'])
        self.assertEqual(items[0]['owner'], '未指定')
        self.assertEqual(self.mock_table.scan.call_count, 2)
        second_kwargs = self.mock_table.scan.call_args_list[1][1]
        self.assertEqual(second_kwargs['ExclusiveStartKey'], {'deposit_id': 'dep-1', 'status': 'ACTIVE'})

    def test_get_deposits_by_maturity_date_handles_pagination(self):
        self.mock_table.query.side_effect = [
            {
                'Items': [{'deposit_id': 'd1', 'status': 'ACTIVE', 'maturity_date': '2026-12-31'}],
                'LastEvaluatedKey': {'deposit_id': 'd1', 'status': 'ACTIVE'},
            },
            {
                'Items': [{'deposit_id': 'd2', 'status': 'ACTIVE', 'maturity_date': '2026-12-31'}],
            },
        ]
        items = self.handler.get_deposits_by_maturity_date('2026-12-31')
        self.assertEqual(len(items), 2)
        self.assertEqual(self.mock_table.query.call_count, 2)

    def test_get_deposit_by_id_found(self):
        sample_item = {
            'deposit_id': 'dep-123',
            'status': 'ACTIVE',
            'bank_code': 'MBB',
            'principal_amount': '50000.0',
            'interest_rate': '3.85',
            'maturity_date': '2025-12-31',
        }
        self.mock_table.get_item.return_value = {'Item': sample_item}

        result = self.handler.get_deposit_by_id('dep-123')
        self.assertEqual(result['deposit_id'], 'dep-123')
        self.assertEqual(result['owner'], '未指定')
        self.assertEqual(result['currency'], 'MYR')
        self.mock_table.get_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )

    def test_get_deposit_by_id_not_found(self):
        self.mock_table.get_item.return_value = {}
        result = self.handler.get_deposit_by_id('non-existent')
        self.assertIsNone(result)

    def test_update_deposit_whitelist_and_updated_at(self):
        updates = {
            'principal_amount': '60000.0',
            'interest_rate': '4.10',
            'owner': '爸爸',
            'evil_injected_field': 'hacked',
            'status': 'CLOSED',
        }
        self.mock_table.update_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}

        success = self.handler.update_deposit('dep-123', updates)
        self.assertTrue(success)
        self.mock_table.update_item.assert_called_once()
        call_kwargs = self.mock_table.update_item.call_args[1]
        self.assertEqual(call_kwargs['Key'], {'deposit_id': 'dep-123', 'status': 'ACTIVE'})
        expr_vals = call_kwargs['ExpressionAttributeValues']
        self.assertEqual(expr_vals[':val_principal_amount'], '60000.0')
        self.assertEqual(expr_vals[':val_owner'], '爸爸')
        self.assertIn(':val_updated_at', expr_vals)
        self.assertNotIn(':val_evil_injected_field', expr_vals)
        self.assertNotIn(':val_status', expr_vals)

    def test_update_deposit_only_disallowed_fields_returns_false(self):
        success = self.handler.update_deposit('dep-123', {'status': 'CLOSED', 'deposit_id': 'other'})
        self.assertFalse(success)
        self.mock_table.update_item.assert_not_called()

    def test_update_deposit_empty_updates(self):
        success = self.handler.update_deposit('dep-123', {})
        self.assertFalse(success)
        self.mock_table.update_item.assert_not_called()

    def test_update_deposit_with_account_full(self):
        updates = {'account_full': '9876543210'}
        self.mock_table.update_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        success = self.handler.update_deposit('dep-123', updates)
        self.assertTrue(success)
        call_kwargs = self.mock_table.update_item.call_args[1]
        self.assertEqual(call_kwargs['ExpressionAttributeValues'][':val_account_tail'], '****3210')

    def test_archive_deposit_uses_dynamodb_transaction(self):
        sample_item = {
            'deposit_id': 'dep-123',
            'status': 'ACTIVE',
            'bank_code': 'MBB',
            'principal_amount': '50000.0',
        }
        self.mock_table.get_item.return_value = {'Item': sample_item}

        success = self.handler.archive_deposit('dep-123')
        self.assertTrue(success)
        # Must use transact_write_items (not non-atomic delete_item + put_item)
        self.mock_table.delete_item.assert_not_called()
        self.mock_table.put_item.assert_not_called()
        self.mock_client.transact_write_items.assert_called_once()
        tx_items = self.mock_client.transact_write_items.call_args[1]['TransactItems']
        self.assertEqual(len(tx_items), 2)
        self.assertIn('Delete', tx_items[0])
        self.assertIn('Put', tx_items[1])
        self.assertEqual(tx_items[0]['Delete']['Key']['status'], {'S': 'ACTIVE'})
        self.assertEqual(tx_items[1]['Put']['Item']['status'], {'S': 'CLOSED'})
        self.assertIn('updated_at', tx_items[1]['Put']['Item'])

    def test_renew_deposit_creates_new_and_archives_old_atomically(self):
        old_item = {
            'deposit_id': 'old-dep-1',
            'status': 'ACTIVE',
            'owner': '妈妈',
            'bank_code': 'PBB',
            'account_tail': '****5678',
            'principal_amount': '80000.0',
            'interest_rate': '3.60',
            'maturity_date': '2026-12-31',
            'tenure_months': 6,
            'maturity_instruction': '本息续存',
            'notes': '促销',
        }
        self.mock_table.get_item.return_value = {'Item': old_item}

        new_dep = self.handler.renew_deposit(
            old_deposit_id='old-dep-1',
            new_interest_rate=3.95,
            new_maturity_date='2027-06-30',
            new_placement_date='2026-12-31',
        )
        self.assertIsNotNone(new_dep)
        self.assertEqual(new_dep['owner'], '妈妈')
        self.assertEqual(new_dep['bank_code'], 'PBB')
        self.assertEqual(new_dep['account_tail'], '****5678')
        self.assertEqual(new_dep['principal_amount'], '80000.0')
        self.assertEqual(new_dep['interest_rate'], '3.95')
        self.assertEqual(new_dep['maturity_date'], '2027-06-30')
        self.assertEqual(new_dep['maturity_instruction'], '本息续存')
        self.assertEqual(new_dep['renewed_from_id'], 'old-dep-1')

        self.mock_client.transact_write_items.assert_called_once()
        tx_items = self.mock_client.transact_write_items.call_args[1]['TransactItems']
        self.assertEqual(len(tx_items), 3)
        self.assertEqual(tx_items[0]['Put']['Item']['status'], {'S': 'ACTIVE'})
        self.assertEqual(tx_items[0]['Put']['Item']['renewed_from_id'], {'S': 'old-dep-1'})
        self.assertEqual(tx_items[1]['Delete']['Key']['deposit_id'], {'S': 'old-dep-1'})
        self.assertEqual(tx_items[1]['Delete']['Key']['status'], {'S': 'ACTIVE'})
        self.assertEqual(tx_items[2]['Put']['Item']['deposit_id'], {'S': 'old-dep-1'})
        self.assertEqual(tx_items[2]['Put']['Item']['status'], {'S': 'CLOSED'})

    def test_scheduler_heartbeat_record_and_get(self):
        self.handler.record_scheduler_heartbeat("2026-12-20T09:00:00+08:00", checked_count=5, sent_count=1)
        self.mock_table.put_item.assert_called_once()
        put_item = self.mock_table.put_item.call_args[1]['Item']
        self.assertEqual(put_item['deposit_id'], HEARTBEAT_DEPOSIT_ID)
        self.assertEqual(put_item['status'], HEARTBEAT_STATUS)
        self.assertEqual(put_item['last_run_at'], "2026-12-20T09:00:00+08:00")

        self.mock_table.get_item.return_value = {'Item': put_item}
        hb = self.handler.get_scheduler_heartbeat()
        self.assertEqual(hb['last_run_at'], "2026-12-20T09:00:00+08:00")

    def test_delete_deposit(self):
        self.mock_table.delete_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        success = self.handler.delete_deposit('dep-123')
        self.assertTrue(success)
        self.mock_table.delete_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )


if __name__ == '__main__':
    unittest.main()
