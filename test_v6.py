import json
import os
import shutil
import sqlite3
import subprocess
import unittest
from unittest.mock import AsyncMock, Mock, patch

import upgrade
import test_upgrade


class V6Tests(unittest.TestCase):
    def test_duplicate_alias_after_baseline(self):
        db = sqlite3.connect(':memory:')
        send = Mock()
        upgrade.process(db, [{'id':'old','sku':'XXL','price':'¥30'}], send)
        item = {'id':'new','sku':' 3xl ','price':'¥20'}
        self.assertEqual(upgrade.process(db,[item,dict(item,sku='XXXL')],send),(1,True))
        self.assertEqual(upgrade.process(db,[dict(item,sku='3XL')],send),(0,True))
        self.assertEqual(upgrade.process(db,[{'id':'old','sku':'2XL','price':'¥30'}],send),(0,True))

    def test_partial_first_scan_does_not_initialize(self):
        db = sqlite3.connect(':memory:')
        with self.assertRaisesRegex(RuntimeError,'Primeira'):
            upgrade.process_scan(db,[{'id':'1','sku':'45'}],Mock(),partial=True)
        self.assertIsNone(db.execute("SELECT value FROM settings WHERE key='initialized'").fetchone())

    def test_notification_failure_does_not_lose_other_results(self):
        db = sqlite3.connect(':memory:')
        send = Mock()
        upgrade.process(db,[],send)
        items = [{'id':'1','sku':'45'}, {'id':'2','sku':'46'}]
        send.side_effect = [RuntimeError('failed'),None]
        with self.assertRaises(RuntimeError):
            upgrade.process(db,items,send)
        send.reset_mock(side_effect=True)
        self.assertEqual(upgrade.process(db,items,send),(1,True))
        self.assertEqual(send.call_args.args[0]['id'],'1')

    @unittest.skipUnless(shutil.which('node'),'Node necessário para testar JS')
    def test_images_execute_actual_extractor(self):
        fixture = r"""
const attrs = [
 {'data-src':'/thumb-200x200.jpg','srcset':'/medium.jpg 600w, /large.jpg 1600w'},
 {'data-original':'/original.jpg','data-src':'/thumb.jpg'},
 {'data-src':'javascript:alert(1)','srcset':'/valid.jpg 800w'},
 {'data-original':'/small-200x200.jpg','srcset':'/large.jpg 1200w'},
 {'data-src':'/placeholder.jpg'}
];
global.location={href:'https://example.com/catalog'};
const cards = attrs.map((a,i)=>({
 querySelector(sel) {
   if(sel==='img.main-img')return {getAttribute:k=>a[k],src:'',currentSrc:'',naturalWidth:0};
   if(sel.startsWith('a['))return {href:'https://example.com/item?itemid='+i};
   return {innerText:'text'};
 },
 querySelectorAll(){return [];}
}));
global.document={querySelectorAll:()=>cards};
console.log(JSON.stringify((EXTRACT)().map(i=>i.image)));
"""
        js = fixture.replace('EXTRACT',upgrade.EXTRACT)
        result = subprocess.run(['node','-e',js],check=True,capture_output=True,text=True)
        self.assertEqual(json.loads(result.stdout),[
            'https://example.com/large.jpg','https://example.com/original.jpg',
            'https://example.com/valid.jpg','https://example.com/large.jpg',''
        ])


class PartialTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_returns_valid_category(self):
        browser, _, factory = test_upgrade.ScanCatalogTests().fixture()
        collect = AsyncMock(side_effect=[['shoe'],RuntimeError('timeout')])
        with self.assertRaises(upgrade.PartialScanError) as ctx:
            await upgrade.scan_catalog(collect,3,factory)
        self.assertEqual(ctx.exception.items,['shoe'])
        browser.close.assert_awaited_once()

    async def test_refusal_stops_scan(self):
        browser, _, factory = test_upgrade.ScanCatalogTests().fixture()
        collect = AsyncMock(side_effect=[['shoe'],RuntimeError('HTTP 429')])
        with self.assertRaisesRegex(RuntimeError,'429'):
            await upgrade.scan_catalog(collect,3,factory)
        browser.close.assert_awaited_once()


class LiveAlertTests(unittest.IsolatedAsyncioTestCase):
    async def test_notification_before_other_category_finishes(self):
        import asyncio
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite'
            with sqlite3.connect(path) as db:
                upgrade.process(db, [], Mock())
            loop = asyncio.get_running_loop()
            notification = asyncio.Event()
            received = []

            def send(item):
                received.append(item['id'])
                loop.call_soon_threadsafe(notification.set)

            item = {'id':'new','sku':'45','price':'¥30'}
            async def collect(browser, category, category_id, limit, on_items=None):
                if category == 'tenis':
                    on_items([item, item])
                    return [item]
                await asyncio.wait_for(notification.wait(), timeout=3)
                return []

            _, _, factory = test_upgrade.ScanCatalogTests().fixture()
            items, sent, initialized = await upgrade.scan_with_alerts(
                collect, 3, path, send, playwright_factory=factory)
            self.assertEqual((len(items), sent, initialized),(1,1,True))
            self.assertEqual(received,['new'])

    async def test_free_priority_and_unverified_zero_skipped(self):
        import asyncio
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite'
            with sqlite3.connect(path) as db:
                upgrade.process(db,[],Mock())
            send = Mock()
            alerts = upgrade.LiveAlerts(path, send)
            paid = {'id':'paid','sku':'45','price':'¥30'}
            free = {'id':'free','sku':'46','price':'¥0'}
            alerts.enqueue([paid, free])
            alerts.enqueue([dict(free,free_verified=True)])
            task = asyncio.create_task(alerts.run())
            await alerts.finish(task)
            self.assertEqual([a.args[0]['id'] for a in send.call_args_list], ['free','paid'])

    async def test_initial_baseline_does_not_stream(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite'
            send = Mock()
            async def collect(browser, category, category_id, limit, on_items=None):
                self.assertIsNone(on_items)
                return [{'id':category,'sku':'45','price':'¥30'}]
            _, _, factory = test_upgrade.ScanCatalogTests().fixture()
            items, sent, initialized = await upgrade.scan_with_alerts(
                collect, 3, path, send, playwright_factory=factory)
            self.assertEqual((len(items),sent,initialized),(2,0,False))
            send.assert_not_called()
