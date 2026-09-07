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

    def test_archive_deposit(self):
        sample_item = {
            'deposit_id': 'dep-123',
            'status': 'ACTIVE',
            'bank_code': 'MBB'
        }
        self.mock_table.get_item.return_value = {'Item': sample_item}
        
        success = self.handler.archive_deposit('dep-123')
        self.assertTrue(success)
        self.mock_table.delete_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )
        self.mock_table.put_item.assert_called_once()
        put_item = self.mock_table.put_item.call_args[1]['Item']
        self.assertEqual(put_item['status'], 'CLOSED')

    def test_delete_deposit(self):
        self.mock_table.delete_item.return_value = {'ResponseMetadata': {'HTTPStatusCode': 200}}
        success = self.handler.delete_deposit('dep-123')
        self.assertTrue(success)
        self.mock_table.delete_item.assert_called_once_with(
            Key={'deposit_id': 'dep-123', 'status': 'ACTIVE'}
        )

if __name__ == '__main__':
    unittest.main()
