import sys
import os
from unittest.mock import MagicMock

# Mock boto3 before importing db
mock_boto3 = MagicMock()
mock_dynamodb = MagicMock()
mock_boto3.resource.return_value = mock_dynamodb
sys.modules['boto3'] = mock_boto3
sys.modules['boto3.dynamodb'] = MagicMock()
sys.modules['boto3.dynamodb.conditions'] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import unittest
from db import DynamoDBHandler

class TestDynamoDBHandler(unittest.TestCase):
    def setUp(self):
        self.mock_table = MagicMock()
        mock_dynamodb.Table.return_value = self.mock_table
        self.handler = DynamoDBHandler()
        self.handler.table = self.mock_table
        self.mock_client = MagicMock()
        self.handler.dynamodb = MagicMock()
        self.handler.dynamodb.meta.client = self.mock_client

    def test_mask_account(self):
        self.assertEqual(self.handler.mask_account("1234567890"), "****7890")
        self.assertEqual(self.handler.mask_account("1234"), "1234")
        self.assertEqual(self.handler.mask_account(""), "")
        self.assertEqual(self.handler.mask_account(None), "")

    def test_get_deposit_by_id_found(self):
        sample_item = {
            'deposit_id': 'dep-123',
            'status': 'ACTIVE',
            'bank_code': 'MBB',
            'principal_amount': '50000.0',
            'interest_rate': '3.85',
            'maturity_date': '2025-12-31'
        }
        self.mock_table.get_item.return_value = {'Item': sample_item}
        
        result = self.handler.get_deposit_by_id('dep-123')
        self.assertEqual(result, sample_item)
        self.mock_table.get_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )

    def test_get_deposit_by_id_not_found(self):
        self.mock_table.get_item.return_value = {}
        result = self.handler.get_deposit_by_id('non-existent')
        self.assertIsNone(result)

    def test_update_deposit_success(self):
        updates = {
            'principal_amount': '60000.0',
            'interest_rate': '4.10'
        }
        self.mock_table.update_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        
        success = self.handler.update_deposit('dep-123', updates)
        self.assertTrue(success)
        self.mock_table.update_item.assert_called_once()
        call_kwargs = self.mock_table.update_item.call_args[1]
        self.assertEqual(call_kwargs['Key'], {'deposit_id': 'dep-123', 'status': 'ACTIVE'})
        self.assertIn(':val_principal_amount', call_kwargs['ExpressionAttributeValues'])
        self.assertEqual(call_kwargs['ExpressionAttributeValues'][':val_principal_amount'], '60000.0')

    def test_update_deposit_requires_existing_item(self):
        # update_item 默认会 upsert，必须加条件防止凭空创建残缺记录
        self.mock_table.update_item.return_value = {}
        self.handler.update_deposit('dep-123', {'interest_rate': '4.10'})
        call_kwargs = self.mock_table.update_item.call_args[1]
        self.assertEqual(call_kwargs['ConditionExpression'], 'attribute_exists(deposit_id)')

    def test_update_deposit_nonexistent_returns_false(self):
        self.mock_table.update_item.side_effect = Exception("ConditionalCheckFailedException")
        self.assertFalse(self.handler.update_deposit('ghost-id', {'interest_rate': '4.10'}))

    def test_update_deposit_empty_updates(self):
        success = self.handler.update_deposit('dep-123', {})
        self.assertFalse(success)
        self.mock_table.update_item.assert_not_called()

    def test_update_deposit_with_account_full(self):
        updates = {
            'account_full': '9876543210'
        }
        self.mock_table.update_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        success = self.handler.update_deposit('dep-123', updates)
        self.assertTrue(success)
        call_kwargs = self.mock_table.update_item.call_args[1]
        self.assertIn(':val_account_tail', call_kwargs['ExpressionAttributeValues'])
        self.assertEqual(call_kwargs['ExpressionAttributeValues'][':val_account_tail'], '****3210')

    def test_archive_deposit_is_atomic(self):
        sample_item = {
            'deposit_id': 'dep-123',
            'status': 'ACTIVE',
            'bank_code': 'MBB'
        }
        self.mock_table.get_item.return_value = {'Item': sample_item}

        success = self.handler.archive_deposit('dep-123')
        self.assertTrue(success)
        # 删除旧记录和写入新记录必须在同一个事务里，不能分开调用
        self.mock_table.delete_item.assert_not_called()
        self.mock_table.put_item.assert_not_called()
        self.mock_client.transact_write_items.assert_called_once()
        items = self.mock_client.transact_write_items.call_args[1]['TransactItems']
        self.assertEqual(len(items), 2)
        delete_op = items[0]['Delete']
        put_op = items[1]['Put']
        self.assertEqual(delete_op['Key'], {'deposit_id': 'dep-123', 'status': 'ACTIVE'})
        self.assertEqual(delete_op['TableName'], self.handler.table_name)
        self.assertEqual(put_op['Item']['status'], 'CLOSED')
        self.assertEqual(put_op['Item']['bank_code'], 'MBB')
        # 原始记录不应被修改 (immutability)
        self.assertEqual(sample_item['status'], 'ACTIVE')

    def test_archive_deposit_transaction_failure_returns_false(self):
        self.mock_table.get_item.return_value = {'Item': {'deposit_id': 'dep-123', 'status': 'ACTIVE'}}
        self.mock_client.transact_write_items.side_effect = Exception("TransactionCanceledException")
        self.assertFalse(self.handler.archive_deposit('dep-123'))

    def test_archive_deposit_missing_returns_false(self):
        self.mock_table.get_item.return_value = {}
        self.assertFalse(self.handler.archive_deposit('ghost-id'))
        self.mock_client.transact_write_items.assert_not_called()

    def test_get_active_deposits_maturing_by_follows_pagination(self):
        self.mock_table.query.side_effect = [
            {'Items': [{'deposit_id': 'a'}], 'LastEvaluatedKey': {'k': 1}},
            {'Items': [{'deposit_id': 'b'}]},
        ]
        result = self.handler.get_active_deposits_maturing_by('2026-12-19')
        self.assertEqual([d['deposit_id'] for d in result], ['a', 'b'])
        self.assertEqual(self.mock_table.query.call_count, 2)
        first_kwargs = self.mock_table.query.call_args_list[0][1]
        second_kwargs = self.mock_table.query.call_args_list[1][1]
        self.assertEqual(first_kwargs['IndexName'], 'MaturityDateIndex')
        self.assertNotIn('ExclusiveStartKey', first_kwargs)
        self.assertEqual(second_kwargs['ExclusiveStartKey'], {'k': 1})

    def test_get_all_active_deposits_queries_index_with_pagination(self):
        self.mock_table.query.side_effect = [
            {'Items': [{'deposit_id': 'a'}], 'LastEvaluatedKey': {'k': 1}},
            {'Items': [{'deposit_id': 'b'}]},
        ]
        result = self.handler.get_all_active_deposits()
        self.assertEqual([d['deposit_id'] for d in result], ['a', 'b'])
        self.mock_table.scan.assert_not_called()
        self.assertEqual(self.mock_table.query.call_args_list[0][1]['IndexName'], 'MaturityDateIndex')
        self.assertEqual(self.mock_table.query.call_args_list[1][1]['ExclusiveStartKey'], {'k': 1})

    def test_delete_deposit(self):
        self.mock_table.delete_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        success = self.handler.delete_deposit('dep-123')
        self.assertTrue(success)
        self.mock_table.delete_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )

if __name__ == '__main__':
    unittest.main()
