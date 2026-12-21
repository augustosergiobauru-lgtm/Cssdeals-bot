"""Monitor pessoal CSSDeals. Credenciais somente em variáveis de ambiente."""
import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
import upgrade

BASE = 'https://www.cssdeals.com'
EXTRACT = r"""() => Array.from(document.querySelectorAll('.mn-product-card'))
 .filter(c => c.querySelector('a[href*="itemid="]'))
 .map(c => {const a=c.querySelector('a[href*="itemid="]'); return {
 id: new URL(a.href).searchParams.get('itemid'), url:a.href,
 title:c.querySelector('h5')?.innerText || 'Produto',
 price:c.querySelector('.mn-price-new')?.innerText || '',
 sku:c.querySelector('.mn-sku')?.innerText || '',
 image:(() => {const img=c.querySelector('img.main-img'); if(!img)return '';
 const cand=[];
 const add=(u,w)=>{if(u && !/loader|placeholder|blank|spacer/i.test(u))cand.push({url:u,width:w||0})};
 const fromSrcset=s=>{(s||'').split(',').forEach(x=>{const p=x.trim().split(/\s+/); if(p[0])add(p[0],parseInt(p[1])||0)})};
 ['data-original','data-full','data-zoom-image','data-large','data-src','data-lazy-src','data-image'].forEach(a=>add(img.getAttribute(a),99999));
 fromSrcset(img.getAttribute('srcset')); fromSrcset(img.getAttribute('data-srcset'));
 c.querySelectorAll('source[srcset]').forEach(s=>fromSrcset(s.getAttribute('srcset')));
 add(img.currentSrc,img.naturalWidth||0); add(img.src,0);
 const dim=u=>{const m=u.match(/(\d{3,4})x(\d{3,4})/)||u.match(/[?&](?:w|width)=(\d{3,4})/); return m?parseInt(m[1]):0};
 cand.forEach(x=>{if(!x.width)x.width=dim(x.url)});
 cand.sort((a,b)=>b.width-a.width);
 const best=cand[0]?.url||'';
 if(!best)return '';
 try{return new URL(best,location.href).href}catch{return best} })()};})"""


def matches(category, sku, title=''):
    text = sku.upper().strip()
    if category == 'camisetas':
        return bool(re.search(r'(?<![A-Z0-9])(?:[234]XL|XXL|XXXL|XXXXL)(?![A-Z0-9])', text))
    # Nunca confundir US, preços ou EU 45.5 com EU 45.
    if re.search(r'(?i)slipper|sandal|flip.flop|拖鞋|凉鞋|chinelo', title):
        return False
    explicit = re.findall(r'(?:EUR?|欧洲码)\s*[:=]?\s*(\d+(?:[.,]\d+)?)', text)
    if explicit:
        return any(n in ('45', '46') for n in explicit)
    if re.search(r'(?<![A-Z])(?:US|UK)(?=\s|\d|$)', text):
        return False
    return bool(re.search(r'(?<![\d.,])(?:45|46)(?![\d.,])', text))


def telegram(method, payload):
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
    if not token:
        raise RuntimeError('Configure TELEGRAM_BOT_TOKEN como segredo.')
    request = urllib.request.Request(
        f'https://api.telegram.org/bot{token}/{method}',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
    except (urllib.error.URLError, TimeoutError):
        # Não imprimir exceções de rede: elas podem conter a URL com token.
        raise RuntimeError('Falha de conexão com Telegram; credencial omitida.') from None
    if not result.get('ok'):
        raise RuntimeError('Telegram recusou a solicitação; confira a configuração.')
    return result['result']


def notify(item):
    return upgrade.notify(item, telegram)

async def collect(browser, category, category_id, max_pages):
    result = {}
    page = await browser.new_page()
    await upgrade.block_heavy(page)
    try:
        response = await page.goto(f'{BASE}/shop-left-sidebar.html?id={category_id}',
                                   wait_until='domcontentloaded', timeout=60000)
        if response and response.status >= 400:
            raise RuntimeError(f'CSSDeals retornou HTTP {response.status}; consulta interrompida.')
        await page.locator('.mn-product-card a[href*="itemid="]').first.wait_for(timeout=60000)
        for number in range(1, max_pages + 1):
            rows = await page.evaluate(EXTRACT)
            if not rows:
                raise RuntimeError('Catálogo vazio ou estrutura alterada; estado anterior preservado.')
            for item in rows:
                if matches(category, item['sku'], item['title']):
                    item['category'] = category
                    result[item['id']] = item
            next_page = page.locator('#pagination a').filter(has_text=re.compile(f'^{number+1}$'))
            if not await next_page.count():
                break
            if number == max_pages:
                raise RuntimeError('Limite de páginas atingido; aumente MAX_PAGES antes de ativar.')
            previous = [r['id'] for r in rows]
            await next_page.click()
            await page.wait_for_function(
                "previous => {const ids=Array.from(document.querySelectorAll('.mn-product-card a.image[href*=\"itemid=\"]')).map(a=>new URL(a.href).searchParams.get('itemid'));return ids.length>0 && JSON.stringify(ids)!==JSON.stringify(previous)}",
                arg=previous, timeout=60000)
            await page.wait_for_timeout(1500)
        await upgrade.verify_free_items(browser, result.values(), matches)
    finally:
        await page.close()
    return list(result.values())


def process(db, items, dry_run=False):
    return upgrade.process(db, items, notify, dry_run)

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--chat-id', action='store_true')
    args = parser.parse_args()
    if args.chat_id:
        updates = telegram('getUpdates', {'allowed_updates': ['message'], 'timeout': 0})
        chats = {u['message']['chat']['id'] for u in updates if u.get('message', {}).get('text') == '/start'
                 and u['message']['chat']['type'] == 'private'}
        print('IDs privados que enviaram /start:', ', '.join(map(str, sorted(chats))) or 'Nenhum. Envie /start novamente.')
        return
    if not args.dry_run and not all(os.environ.get(k) for k in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID')):
        raise RuntimeError('Configure os dois segredos Telegram antes de executar.')
    if not args.dry_run:
        state = Path(os.environ.get('STATE_PATH', 'data/state.sqlite'))
        state.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(state) as db:
            upgrade.receive_commands(db, telegram)
    items = await upgrade.scan_catalog(collect, int(os.environ.get('MAX_PAGES', '100')))
    path = Path(os.environ.get('STATE_PATH', 'data/state.sqlite'))
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        sent, initialized = process(db, items, args.dry_run)
    print(f'Correspondências: {len(items)}. Novos avisos: {sent}.')
    if not initialized and not args.dry_run:
        telegram('sendMessage', {'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text':
            f'Monitor CSSDeals iniciado. Registrei {len(items)} anúncios existentes. Próximos avisos: tênis EU 45/46 e camisetas 2XL/3XL/4XL.'})


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as error:
        print(f'Execução interrompida ({type(error).__name__}). Confira acesso ao catálogo, segredos e limites; nenhum token será exibido.')
        raise SystemExit(1)



