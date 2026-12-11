import sqlite3
import unittest
from unittest.mock import Mock, patch
import upgrade

class UpgradeTests(unittest.TestCase):
    def test_price_history(self):
        db=sqlite3.connect(':memory:')
        send=Mock()
        item={'id':'1','sku':'45','price':'¥100'}
        self.assertEqual(upgrade.process(db,[item],send),(0,False))
        self.assertEqual(upgrade.process(db,[dict(item,price='¥35')],send),(1,True))
        self.assertEqual(send.call_args.args[0]['previous_price'],'100')
        self.assertEqual(upgrade.process(db,[dict(item,price='¥35')],send),(0,True))
    def test_photo_fallback(self):
        item={'category':'tenis','title':'Teste','price':'¥35','sku':'45','url':'https://example.com','image':'https://example.com/a.jpg'}
        send=Mock(side_effect=[RuntimeError(),None])
        with patch.dict('os.environ',{'TELEGRAM_CHAT_ID':'test','CNY_BRL_RATE':'1.09'}):
            upgrade.notify(item,send)
        self.assertEqual(send.call_args.args[0],'sendMessage')
        self.assertIn('38.15',send.call_args.args[1]['text'])
    def test_currency(self):
        self.assertIsNone(upgrade.money('$35'))
        self.assertIsNone(upgrade.money('3500 points'))
