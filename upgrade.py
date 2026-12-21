"""Shared collection, notification and state logic."""
import asyncio
import hashlib
import os
import re
import time
from urllib.parse import urlsplit
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

async def block_heavy(page):
    """Não baixar foto/fonte/vídeo: o monitor só lê texto e atributos do DOM.
    A URL da foto continua no atributo da tag, então o alerta não perde a imagem."""
    async def handler(route):
        if route.request.resource_type in ('image', 'font', 'media'):
            await route.abort()
        else:
            await route.continue_()
    await page.route('**/*', handler)


async def scan_catalog(collect, max_pages, playwright_factory=None):
    """Reuse one Chromium process, keeping category pages isolated."""
    if playwright_factory is None:
        from playwright.async_api import async_playwright
        playwright_factory = async_playwright
    items = []
    started = time.monotonic()
    async with playwright_factory() as pw:
        browser = await pw.chromium.launch()
        print(f'Chromium iniciado em {time.monotonic() - started:.1f}s (uma vez por consulta).', flush=True)
        try:
            # As duas categorias em paralelo, cada uma na sua página: o tempo
            # da consulta vira o da categoria mais lenta, não a soma das duas.
            results = await asyncio.gather(
                collect(browser, 'tenis', 11, max_pages),
                collect(browser, 'camisetas', 14, max_pages))
            for result in results:
                items.extend(result)
        finally:
            await browser.close()
    return items


def image_url(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def money(value):
    m = re.fullmatch(r'\s*(?:¥|￥|CNY|RMB)\s*(\d+(?:\.\d{1,2})?)\s*', str(value), re.I)
    return Decimal(m[1]) if m else None

def rate():
    try:
        x = Decimal(os.getenv('CNY_BRL_RATE', '1.09'))
        return x if x.is_finite() and x > 0 else None
    except InvalidOperation:
        return None

def notify(item, telegram):
    chat = os.environ.get('TELEGRAM_CHAT_ID')
    if not chat:
        raise RuntimeError('Configure TELEGRAM_CHAT_ID.')
    label = '🎁 PRODUTO GRÁTIS — ¥0' if item.get('free_verified') else ('Queda de preço' if item.get('previous_price') else 'Novidade')
    text = f"{label} CSSDeals · {item['category']}\n{item['title']}\nPreço: {item['price']}\nTamanho anunciado: {item['sku']}"
    p, r = money(item['price']), rate()
    if p is not None and r is not None:
        text += f"\nEstimativa: R$ {(p/r).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f} (sem frete/impostos)"
    if item.get('previous_price'):
        text += f"\nAnterior: ¥{item['previous_price']}"
    if item.get('free_verified'):
        text += '\nZero pontos exigidos; estoque indicado no site. Frete e impostos à parte.'
    url = item['url']
    image = image_url(item.get('image') or '')
    original = {'reply_markup': {'inline_keyboard': [[{'text': 'Abrir imagem original', 'url': image}]]}} if image else {}
    if image and len(text)+len(url)+1 <= 1024:
        try:
            telegram('sendPhoto', {'chat_id':chat,'photo':image,'caption':text+'\n'+url, **original})
            return
        except RuntimeError:
            pass
    telegram('sendMessage', {'chat_id':chat,'text':text[:3500]+'\n'+url, **original})

def process(db, items, notify, dry_run=False):
    db.execute('CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS prices (key TEXT PRIMARY KEY, amount TEXT)')
    initialized = bool(db.execute("SELECT value FROM settings WHERE key='initialized'").fetchone())
    sent = 0
    db.execute('CREATE TABLE IF NOT EXISTS free_seen (key TEXT PRIMARY KEY)')
    for item in sorted(items, key=lambda x: not x.get('free_verified', False)):
        key = hashlib.sha256(f"{item['id']}|{item['sku']}".encode()).hexdigest()
        seen = db.execute('SELECT 1 FROM seen WHERE key=?',(key,)).fetchone()
        row = db.execute('SELECT amount FROM prices WHERE key=?',(key,)).fetchone()
        current = money(item.get('price',''))
        previous = Decimal(row[0]) if row else None
        if current == 0 and not item.get('free_verified'):
            continue
        free = current == 0 and item.get('free_verified') is True
        free_new = free and not db.execute('SELECT 1 FROM free_seen WHERE key=?',(key,)).fetchone()
        drop = previous is not None and current is not None and current < previous
        if dry_run:
            if not seen or drop or free_new:
                print(item)
            continue
        if free_new or (initialized and not free and (not seen or drop)):
            event = dict(item)
            if drop:
                event['previous_price'] = str(previous)
            notify(event)
            sent += 1
        if free_new:
            db.execute('INSERT OR IGNORE INTO free_seen VALUES (?)',(key,))
        db.execute('INSERT OR IGNORE INTO seen VALUES (?)',(key,))
        if current is not None:
            db.execute('INSERT OR REPLACE INTO prices VALUES (?,?)',(key,str(current)))
        db.commit()
    if not dry_run:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('initialized','1')")
        db.commit()
    return sent, initialized


def receive_commands(db, telegram):
    """Poll owner-only private messages; save settings before acknowledging."""
    db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
    def get(key, default=None):
        row = db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return row[0] if row else default
    def put(key, value):
        db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(key,str(value)))
    saved = get('cny_brl_rate')
    if saved:
        os.environ['CNY_BRL_RATE'] = saved
    owner = os.getenv('TELEGRAM_CHAT_ID','')
    if not owner.isdecimal() or int(owner) <= 0:
        return
    offset = int(get('telegram_offset','0'))
    try:
        updates = telegram('getUpdates',{'offset':offset,'limit':100,'timeout':0,'allowed_updates':['message']})
        for update in sorted(updates,key=lambda u:u['update_id']):
            if update['update_id'] < offset:
                continue
            msg = update.get('message',{})
            chat, sender = msg.get('chat',{}), msg.get('from',{})
            if chat.get('type') == 'private' and str(chat.get('id')) == owner and str(sender.get('id')) == owner:
                parts = msg.get('text','').strip().split()
                command = parts[0].lower() if parts else ''
                reply = None
                if command == '/cotacao':
                    if len(parts) == 1:
                        reply = f'Cotação atual: R$ 1 = ¥{rate()}.'
                    elif len(parts) == 2 and re.fullmatch(r'[0-9]{1,2}(?:[.,][0-9]{1,4})?',parts[1]):
                        value = Decimal(parts[1].replace(',','.'))
                        if Decimal('0.01') <= value <= Decimal('10'):
                            put('cny_brl_rate',value)
                            db.commit()
                            os.environ['CNY_BRL_RATE'] = str(value)
                            reply = f'Cotação atualizada: R$ 1 = ¥{value}.'
                    if reply is None:
                        reply = 'Valor inválido. Use /cotacao 1,05 (entre 0,01 e 10).'
                elif command == '/config':
                    reply = f'Cotação: R$ 1 = ¥{rate()}.\nTênis: EU 45/46\nCamisetas: 2XL/3XL/4XL\nMonitoramento: agendado a cada 5 minutos; sujeito a atrasos.'
                if reply:
                    telegram('sendMessage',{'chat_id':owner,'text':reply})
            offset = update['update_id'] + 1
            put('telegram_offset',offset)
            db.commit()
        print(f'Consulta de comandos Telegram concluída ({len(updates)} atualizações).')
    except RuntimeError:
        print('Consulta de comandos indisponível; monitoramento continuará.')


def confirm_free(detail, category, matches):
    """Fail closed on missing price, stock, points or mismatched size."""
    return (money(detail.get('price','')) == 0
            and detail.get('points','') == '0'
            and str(detail.get('stock','')).isdigit()
            and int(detail['stock']) > 0
            and detail.get('buy') is True
            and matches(category, detail.get('size',''), detail.get('title','')))

async def verify_free_items(browser, items, matches):
    """Only revisit explicit zero-price candidates via the normal detail page."""
    from urllib.parse import urlparse, parse_qs
    candidates = [i for i in items if money(i.get('price','')) == 0]
    if not candidates:
        print('Grátis: nenhum candidato no catálogo filtrado.')
        return
    page = await browser.new_page()
    await block_heavy(page)
    verified = 0
    try:
        for item in candidates:
            parsed = urlparse(item.get('url',''))
            if (parsed.scheme != 'https' or parsed.hostname not in ('www.cssdeals.com','cssdeals.com')
                or parsed.path != '/product-detail.html' or parse_qs(parsed.query).get('itemid') != [item['id']]):
                continue
            try:
                response = await page.goto(item['url'],wait_until='domcontentloaded',timeout=30000)
                if response and response.status >= 400:
                    print('Grátis: consulta de detalhe recusada; verificação interrompida.')
                    break
                await page.locator('.single-pro-content .final-price').wait_for(state='visible', timeout=15000)
                detail = await page.evaluate("""() => {
                    const c=document.querySelector('.single-pro-content');
                    const price=c?.querySelector('.final-price');
                    const button=c?.querySelector('button.buynow');
                    return {price:price?.firstChild?.textContent?.trim() || '',
                        points:price?.querySelector('b i')?.innerText?.trim() || '',
                        stock:c?.querySelector('.qty-input')?.getAttribute('data') || '',
                        size:c?.querySelector('.mn-single-desc')?.innerText || '',
                        title:c?.querySelector('.mn-single-title')?.innerText || '',
                        buy:!!button && !button.disabled && button.getClientRects().length>0};
                }""")
                if confirm_free(detail,item['category'],matches):
                    item['free_verified'] = True
                    verified += 1
            except Exception:
                print('Grátis: detalhe não confirmado; candidato ignorado.')
                break
    finally:
        await page.close()
    print(f'Grátis: {len(candidates)} candidatos; {verified} confirmados pelo catálogo.')
