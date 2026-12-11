"""Shared V2 notification and state logic; no additional site requests."""
import hashlib
import os
import re
from decimal import Decimal, InvalidOperation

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
    label = 'Queda de preço' if item.get('previous_price') else 'Novidade'
    text = f"{label} CSSDeals · {item['category']}\n{item['title']}\nPreço: {item['price']}\nTamanho anunciado: {item['sku']}"
    p, r = money(item['price']), rate()
    if p is not None and r is not None:
        text += f"\nEstimativa: R$ {p*r:.2f} (sem frete/impostos)"
    if item.get('previous_price'):
        text += f"\nAnterior: ¥{item['previous_price']}"
    url = item['url']
    if item.get('image') and len(text)+len(url)+1 <= 1024:
        try:
            telegram('sendPhoto', {'chat_id':chat,'photo':item['image'],'caption':text+'\n'+url})
            return
        except RuntimeError:
            pass
    telegram('sendMessage', {'chat_id':chat,'text':text[:3500]+'\n'+url})

def process(db, items, notify, dry_run=False):
    db.execute('CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS prices (key TEXT PRIMARY KEY, amount TEXT)')
    initialized = bool(db.execute("SELECT value FROM settings WHERE key='initialized'").fetchone())
    sent = 0
    for item in items:
        key = hashlib.sha256(f"{item['id']}|{item['sku']}".encode()).hexdigest()
        seen = db.execute('SELECT 1 FROM seen WHERE key=?',(key,)).fetchone()
        row = db.execute('SELECT amount FROM prices WHERE key=?',(key,)).fetchone()
        current = money(item.get('price',''))
        previous = Decimal(row[0]) if row else None
        drop = previous is not None and current is not None and current < previous
        if dry_run:
            if not seen or drop:
                print(item)
            continue
        if initialized and (not seen or drop):
            event = dict(item)
            if drop:
                event['previous_price'] = str(previous)
            notify(event)
            sent += 1
        db.execute('INSERT OR IGNORE INTO seen VALUES (?)',(key,))
        if current is not None:
            db.execute('INSERT OR REPLACE INTO prices VALUES (?,?)',(key,str(current)))
        db.commit()
    if not dry_run:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('initialized','1')")
        db.commit()
    return sent, initialized
