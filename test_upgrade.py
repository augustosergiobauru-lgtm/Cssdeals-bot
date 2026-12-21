import sqlite3
import unittest
from unittest.mock import AsyncMock, Mock, patch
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
        self.assertIn('32.11',send.call_args.args[1]['text'])
    def test_conversion_180_yuan(self):
        item={'category':'tenis','title':'Teste','price':'¥180','sku':'46','url':'https://example.com'}
        send=Mock()
        with patch.dict('os.environ',{'TELEGRAM_CHAT_ID':'test','CNY_BRL_RATE':'1.06'}):
            upgrade.notify(item,send)
        self.assertIn('R$ 169.81',send.call_args.args[1]['text'])

    def test_currency(self):
        self.assertIsNone(upgrade.money('$35'))
        self.assertIsNone(upgrade.money('3500 points'))


    def test_owner_commands_and_persistence(self):
        db=sqlite3.connect(':memory:')
        def msg(i, uid, text):
            return {'update_id':i,'message':{'chat':{'id':uid,'type':'private'},'from':{'id':uid},'text':text}}
        send=Mock(side_effect=[[msg(1,12,'/cotacao 9'),msg(2,11,'/cotacao 1,05'),msg(3,11,'/cotacao NaN'),msg(4,11,'/config')],None,None,None,[]])
        with patch.dict('os.environ',{'TELEGRAM_CHAT_ID':'11','CNY_BRL_RATE':'1.09'}):
            upgrade.receive_commands(db,send)
            self.assertEqual(str(upgrade.rate()),'1.05')
            self.assertEqual(send.call_count,4)
            self.assertEqual(send.call_args.args[1]['chat_id'],'11')
            import os
            os.environ['CNY_BRL_RATE']='1.09'
            upgrade.receive_commands(db,send)
            self.assertEqual(str(upgrade.rate()),'1.05')
            self.assertEqual(send.call_args.args[1]['offset'],5)


    def test_free_verification_and_dedup(self):
        from monitor import matches
        d={'price':'¥0','points':'0','stock':'1','size':'46','title':'Sneakers','buy':True}
        self.assertTrue(upgrade.confirm_free(d,'tenis',matches))
        for bad in ({'stock':'0'},{'points':'10'},{'price':''},{'size':'43'},{'buy':False},{'points':''}):
            self.assertFalse(upgrade.confirm_free(dict(d,**bad),'tenis',matches))
        db=sqlite3.connect(':memory:')
        send=Mock()
        item={'id':'1','sku':'46','price':'¥0'}
        self.assertEqual(upgrade.process(db,[item],send),(0,False))
        self.assertEqual(upgrade.process(db,[dict(item,free_verified=True)],send),(1,True))
        self.assertEqual(upgrade.process(db,[dict(item,free_verified=True)],send),(0,True))


class ScanCatalogTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        browser = Mock(close=AsyncMock())
        pw = Mock(chromium=Mock(launch=AsyncMock(return_value=browser)))
        context = Mock(__aenter__=AsyncMock(return_value=pw), __aexit__=AsyncMock(return_value=False))
        return browser, pw, Mock(return_value=context)

    async def test_categories_share_one_browser(self):
        browser, pw, factory = self.fixture()
        collect = AsyncMock(side_effect=[['shoe'], ['shirt']])
        self.assertEqual(await upgrade.scan_catalog(collect, 3, factory), ['shoe', 'shirt'])
        pw.chromium.launch.assert_awaited_once()
        self.assertEqual([call.args for call in collect.await_args_list],
                         [(browser, 'tenis', 11, 3), (browser, 'camisetas', 14, 3)])
        browser.close.assert_awaited_once()

    async def test_first_category_failure_stops_scan_and_closes_browser(self):
        browser, _, factory = self.fixture()
        collect = AsyncMock(side_effect=RuntimeError('HTTP 403'))
        with self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
            await upgrade.scan_catalog(collect, 3, factory)
        collect.assert_awaited_once()
        browser.close.assert_awaited_once()

class OriginalImageTests(unittest.TestCase):
    def test_original_link_survives_photo_fallback(self):
        image = 'https://example.com/original.jpg'
        item = {'category':'tenis', 'title':'Teste', 'price':'¥35', 'sku':'45',
                'url':'https://example.com/item', 'image':image}
        send = Mock(side_effect=[RuntimeError(), None])
        with patch.dict('os.environ', {'TELEGRAM_CHAT_ID':'test'}):
            upgrade.notify(item, send)
        for called in send.call_args_list:
            self.assertEqual(called.args[1]['reply_markup']['inline_keyboard'][0][0]['url'], image)
        self.assertEqual([c.args[0] for c in send.call_args_list], ['sendPhoto', 'sendMessage'])
