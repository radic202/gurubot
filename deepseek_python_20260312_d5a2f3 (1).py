import telebot
import sqlite3
import uuid
import random
import os
import sys
import logging
from datetime import datetime
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from contextlib import contextmanager
from functools import lru_cache
import threading
from queue import Queue

# Настройка логирования (минимум логов для скорости)
logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.environ.get('BOT_TOKEN', "8455963846:AAHCILQalhhEn7enFrEWQKqZahthok3bmrc")
ADMIN_ID = int(os.environ.get('ADMIN_ID', 8064526728))
# ===============================================

# Создаем бота с минимальными таймаутами
bot = telebot.TeleBot(BOT_TOKEN)

# ================== БАЗА ДАННЫХ С ПУЛОМ СОЕДИНЕНИЙ ==================
class DatabasePool:
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialize()
            return cls._instance
    
    def _initialize(self):
        self.db_path = 'safelink.db'
        self.local = threading.local()
        self._init_db()
        logger.info("✅ Пул БД инициализирован")
    
    def _init_db(self):
        """Инициализация базы данных"""
        conn = self._get_connection()
        try:
            c = conn.cursor()
            
            # Оптимизации SQLite для скорости
            c.execute('PRAGMA journal_mode=MEMORY')
            c.execute('PRAGMA synchronous=OFF')
            c.execute('PRAGMA cache_size=10000')
            c.execute('PRAGMA temp_store=MEMORY')
            c.execute('PRAGMA mmap_size=30000000000')
            
            # Пользователи
            c.execute('''CREATE TABLE IF NOT EXISTS users
                         (user_id INTEGER PRIMARY KEY,
                          username TEXT,
                          first_name TEXT,
                          rating REAL DEFAULT 5.0,
                          deals INTEGER DEFAULT 0,
                          balance_rub INTEGER DEFAULT 0,
                          balance_ton REAL DEFAULT 0,
                          balance_stars INTEGER DEFAULT 0,
                          is_admin INTEGER DEFAULT 0,
                          nft_gifts INTEGER DEFAULT 0,
                          reg_date TEXT)''')
            
            # Сделки
            c.execute('''CREATE TABLE IF NOT EXISTS trades
                         (id TEXT PRIMARY KEY,
                          seller_id INTEGER,
                          buyer_id INTEGER,
                          amount INTEGER,
                          currency TEXT DEFAULT 'RUB',
                          item TEXT,
                          status TEXT,
                          created TEXT)''')
            
            # Заявки на вывод
            c.execute('''CREATE TABLE IF NOT EXISTS withdrawals
                         (id INTEGER PRIMARY KEY AUTOINCREMENT,
                          user_id INTEGER,
                          amount INTEGER,
                          currency TEXT,
                          card_details TEXT,
                          bank_name TEXT,
                          status TEXT DEFAULT 'pending',
                          created TEXT,
                          processed TEXT)''')
            
            # Заявки на админку
            c.execute('''CREATE TABLE IF NOT EXISTS admin_requests
                         (id INTEGER PRIMARY KEY AUTOINCREMENT,
                          user_id INTEGER,
                          username TEXT,
                          first_name TEXT,
                          status TEXT DEFAULT 'pending',
                          created TEXT)''')
            
            # Делаем главного админа админом
            c.execute("UPDATE users SET is_admin = 1 WHERE user_id = ?", (ADMIN_ID,))
            c.execute("INSERT OR IGNORE INTO users (user_id, is_admin) VALUES (?, 1)", (ADMIN_ID,))
            
            # Индексы для скорости
            c.execute('CREATE INDEX IF NOT EXISTS idx_trades_seller ON trades(seller_id)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_trades_buyer ON trades(buyer_id)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_withdrawals_user ON withdrawals(user_id)')
            
            conn.commit()
        finally:
            conn.close()
    
    def _get_connection(self):
        conn = sqlite3.connect(self.db_path, timeout=1, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn
    
    @contextmanager
    def get_connection(self):
        conn = self._get_connection()
        try:
            yield conn
        finally:
            conn.close()

# Глобальный экземпляр пула БД
db = DatabasePool()

# ================== КЭШИРОВАНИЕ В ПАМЯТИ ==================
class MemoryCache:
    def __init__(self):
        self.trades = {}
        self.users = {}
        self.admins = set()
        self.trade_messages = {}
        self.user_states = {}
        self.temp_trade = {}
        self.temp_withdraw = {}
        self._lock = threading.Lock()
    
    def get_trade(self, trade_id):
        return self.trades.get(trade_id)
    
    def set_trade(self, trade_id, trade_data):
        self.trades[trade_id] = trade_data
    
    def update_trade_status(self, trade_id, status):
        if trade_id in self.trades:
            self.trades[trade_id]['status'] = status
    
    def get_user(self, user_id):
        return self.users.get(user_id)
    
    def set_user(self, user_id, user_data):
        self.users[user_id] = user_data
    
    def is_admin(self, user_id):
        return user_id in self.admins
    
    def set_admin(self, user_id):
        self.admins.add(user_id)
    
    def remove_admin(self, user_id):
        self.admins.discard(user_id)
    
    def add_trade_message(self, user_id, trade_id, message_id):
        with self._lock:
            if user_id not in self.trade_messages:
                self.trade_messages[user_id] = {}
            if trade_id not in self.trade_messages[user_id]:
                self.trade_messages[user_id][trade_id] = []
            self.trade_messages[user_id][trade_id].append(message_id)
    
    def get_trade_messages(self, user_id, trade_id):
        return self.trade_messages.get(user_id, {}).get(trade_id, [])
    
    def clear_trade_messages(self, user_id, trade_id):
        with self._lock:
            if user_id in self.trade_messages and trade_id in self.trade_messages[user_id]:
                del self.trade_messages[user_id][trade_id]

# Глобальный кэш
cache = MemoryCache()

# ================== ДАННЫЕ ДЛЯ ТОПА ==================
TOP_USERS = [
    {"name": "DARKNESS", "rating": 5, "deals": 156, "nft": 42, "max_deal": 5500},
    {"name": "CRYPTO KING", "rating": 5, "deals": 143, "nft": 38, "max_deal": 5200},
    {"name": "NFT LORD", "rating": 5, "deals": 128, "nft": 35, "max_deal": 5600},
    {"name": "WHALE", "rating": 5, "deals": 115, "nft": 31, "max_deal": 5400},
    {"name": "DIAMOND HANDS", "rating": 4, "deals": 98, "nft": 28, "max_deal": 4800},
    {"name": "MOON BOY", "rating": 4, "deals": 87, "nft": 25, "max_deal": 5100},
    {"name": "SATOSHI", "rating": 4, "deals": 76, "nft": 22, "max_deal": 5300},
    {"name": "VITALIK", "rating": 4, "deals": 65, "nft": 19, "max_deal": 5000},
    {"name": "PEPE GOD", "rating": 4, "deals": 54, "nft": 17, "max_deal": 4700},
    {"name": "WOJAK", "rating": 4, "deals": 48, "nft": 15, "max_deal": 4900},
    {"name": "APE KING", "rating": 3, "deals": 42, "nft": 13, "max_deal": 4300},
    {"name": "BEAR WHISPER", "rating": 3, "deals": 37, "nft": 12, "max_deal": 4100},
    {"name": "BULL RUN", "rating": 3, "deals": 32, "nft": 10, "max_deal": 4500},
    {"name": "HODLER", "rating": 3, "deals": 28, "nft": 9, "max_deal": 3900},
    {"name": "FOMO KING", "rating": 3, "deals": 25, "nft": 8, "max_deal": 4200},
    {"name": "REKT", "rating": 2, "deals": 21, "nft": 7, "max_deal": 3800},
    {"name": "PUMP IT", "rating": 2, "deals": 18, "nft": 6, "max_deal": 3600},
    {"name": "DUMP IT", "rating": 2, "deals": 15, "nft": 5, "max_deal": 3400},
    {"name": "WHITEPAPER", "rating": 2, "deals": 12, "nft": 4, "max_deal": 3200},
    {"name": "ROADMAP", "rating": 2, "deals": 10, "nft": 3, "max_deal": 3000},
]

# ================== БЫСТРЫЕ ФУНКЦИИ БД ==================
def add_user(user_id, username, first_name):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("""INSERT OR IGNORE INTO users 
                         (user_id, username, first_name, rating, deals, balance_rub, balance_ton, balance_stars, is_admin, nft_gifts, reg_date) 
                         VALUES (?, ?, ?, 5.0, 0, 0, 0, 0, 0, ?, ?)""",
                      (user_id, username, first_name, random.randint(1, 30), datetime.now().strftime("%d.%m.%Y")))
            conn.commit()
        
        cache.set_user(user_id, {'first_name': first_name, 'username': username})
        if user_id == ADMIN_ID:
            cache.set_admin(user_id)
        return True
    except Exception as e:
        return False

def check_is_admin(user_id):
    if cache.is_admin(user_id):
        return True
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT is_admin FROM users WHERE user_id = ?", (user_id,))
            result = c.fetchone()
            is_admin = result and result['is_admin'] == 1
            if is_admin:
                cache.set_admin(user_id)
            return is_admin
    except Exception:
        return False

def get_user_balance(user_id):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT balance_rub, balance_ton, balance_stars FROM users WHERE user_id = ?", (user_id,))
            balance = c.fetchone()
            return (balance['balance_rub'], balance['balance_ton'], balance['balance_stars']) if balance else (0, 0, 0)
    except Exception:
        return (0, 0, 0)

def update_balance(user_id, amount, currency='RUB', operation='add'):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            field = 'balance_rub'
            if currency == 'TON':
                field = 'balance_ton'
            elif currency == 'STARS':
                field = 'balance_stars'
            
            sign = '+' if operation == 'add' else '-'
            c.execute(f"UPDATE users SET {field} = {field} {sign} ? WHERE user_id = ?", (amount, user_id))
            conn.commit()
        return True
    except Exception:
        return False

def increment_user_deals(user_id):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("UPDATE users SET deals = deals + 1 WHERE user_id = ?", (user_id,))
            conn.commit()
        return True
    except Exception:
        return False

def get_user_trades(user_id):
    """Получает список сделок пользователя"""
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''SELECT * FROM trades 
                         WHERE seller_id = ? OR buyer_id = ? 
                         ORDER BY created DESC LIMIT 20''', (user_id, user_id))
            return c.fetchall()
    except Exception:
        return []

def get_user_withdrawals(user_id):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''SELECT * FROM withdrawals 
                         WHERE user_id = ? 
                         ORDER BY created DESC LIMIT 10''', (user_id,))
            return c.fetchall()
    except Exception:
        return []

def get_all_withdrawals(status='pending'):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''SELECT * FROM withdrawals 
                         WHERE status = ? 
                         ORDER BY created ASC''', (status,))
            return c.fetchall()
    except Exception:
        return []

def update_withdrawal_status(withdrawal_id, status):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''UPDATE withdrawals 
                         SET status = ?, processed = ? 
                         WHERE id = ?''',
                      (status, datetime.now().strftime("%d.%m.%Y %H:%M"), withdrawal_id))
            conn.commit()
        return True
    except Exception:
        return False

def create_withdrawal(user_id, amount, currency, bank_name, card_details):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''INSERT INTO withdrawals 
                         (user_id, amount, currency, bank_name, card_details, created)
                         VALUES (?, ?, ?, ?, ?, ?)''',
                      (user_id, amount, currency, bank_name, card_details, 
                       datetime.now().strftime("%d.%m.%Y %H:%M")))
            conn.commit()
            return c.lastrowid
    except Exception:
        return None

def create_trade(seller_id, buyer_id, item, amount, currency='RUB'):
    trade_id = str(uuid.uuid4())[:6].upper()
    
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''INSERT INTO trades 
                         (id, seller_id, buyer_id, amount, currency, item, status, created)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                      (trade_id, seller_id, buyer_id, amount, currency, item, 'waiting',
                       datetime.now().strftime("%d.%m.%Y %H:%M")))
            conn.commit()
        
        trade_data = {
            'id': trade_id,
            'seller_id': seller_id,
            'buyer_id': buyer_id,
            'amount': amount,
            'currency': currency,
            'item': item,
            'status': 'waiting',
            'created': datetime.now().strftime("%d.%m.%Y %H:%M")
        }
        cache.set_trade(trade_id, trade_data)
        return trade_id
    except Exception:
        return None

def get_trade(trade_id):
    # Сначала проверяем кэш
    cached = cache.get_trade(trade_id)
    if cached:
        return (cached['id'], cached['seller_id'], cached['buyer_id'], cached['amount'],
                cached['currency'], cached['item'], cached['status'], cached['created'])
    
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
            trade = c.fetchone()
            
            if trade:
                trade_dict = dict(trade)
                cache.set_trade(trade_id, trade_dict)
            return trade
    except Exception:
        return None

def update_status(trade_id, status):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("UPDATE trades SET status = ? WHERE id = ?", (status, trade_id))
            conn.commit()
        
        cache.update_trade_status(trade_id, status)
        return True
    except Exception:
        return False

def get_user_info(user_id):
    cached = cache.get_user(user_id)
    if cached:
        return cached['first_name'], cached['username']
    
    try:
        user = bot.get_chat(user_id)
        first_name = user.first_name
        username = user.username or "нет"
        cache.set_user(user_id, {'first_name': first_name, 'username': username})
        return first_name, username
    except Exception:
        return "Неизвестно", None

def get_user_rating(user_id):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT rating, deals, nft_gifts FROM users WHERE user_id = ?", (user_id,))
            result = c.fetchone()
            return (result['rating'], result['deals'], result['nft_gifts']) if result else (5.0, 0, 0)
    except Exception:
        return (5.0, 0, 0)

def create_admin_request(user_id, username, first_name):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''INSERT INTO admin_requests 
                         (user_id, username, first_name, created)
                         VALUES (?, ?, ?, ?)''',
                      (user_id, username, first_name, datetime.now().strftime("%d.%m.%Y %H:%M")))
            conn.commit()
            return c.lastrowid
    except Exception:
        return None

def get_pending_admin_requests():
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''SELECT * FROM admin_requests 
                         WHERE status = 'pending' 
                         ORDER BY created ASC''')
            return c.fetchall()
    except Exception:
        return []

def update_admin_request_status(request_id, status):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute('''UPDATE admin_requests 
                         SET status = ? 
                         WHERE id = ?''', (status, request_id))
            conn.commit()
        return True
    except Exception:
        return False

def set_user_admin(user_id, is_admin=1):
    try:
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("UPDATE users SET is_admin = ? WHERE user_id = ?", (is_admin, user_id))
            conn.commit()
        
        if is_admin:
            cache.set_admin(user_id)
        else:
            cache.remove_admin(user_id)
        return True
    except Exception:
        return False

# ================== КЛАВИАТУРЫ ==================
def main_menu():
    markup = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        KeyboardButton("🛒 Создать сделку"),
        KeyboardButton("👤 Профиль"),
        KeyboardButton("💰 Баланс"),
        KeyboardButton("💸 Вывод средств"),
        KeyboardButton("💳 Реквизиты"),
        KeyboardButton("📊 Мои заявки"),
        KeyboardButton("🏆 Топ рейтинга"),
        KeyboardButton("❓ Помощь")
    )
    return markup

def admin_menu():
    markup = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        KeyboardButton("📋 Заявки на вывод"),
        KeyboardButton("👑 Заявки в админы"),
        KeyboardButton("◀️ Назад")
    )
    return markup

def cancel_keyboard():
    markup = ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(KeyboardButton("❌ Отмена"))
    return markup

def currency_keyboard():
    markup = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        KeyboardButton("🇷🇺 RUB"),
        KeyboardButton("💎 TON"),
        KeyboardButton("⭐ STARS"),
        KeyboardButton("❌ Отмена")
    )
    return markup

def bank_keyboard():
    markup = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.add(
        KeyboardButton("🏦 Тинькофф"),
        KeyboardButton("🏦 Сбербанк"),
        KeyboardButton("🏦 Альфа-Банк"),
        KeyboardButton("🏦 ВТБ"),
        KeyboardButton("🏦 Другой банк"),
        KeyboardButton("❌ Отмена")
    )
    return markup

def get_status_text(status):
    statuses = {
        'waiting': '⏳ Ожидает',
        'accepted': '✅ Принята',
        'paid': '💰 Оплачена',
        'sent': '🎁 Отправлен',
        'delivered': '📦 Получен',
        'done': '🎉 Завершена',
        'cancelled': '❌ Отменена',
        'rejected': '🚫 Отказано',
        'problem': '⚠️ Проблема'
    }
    return statuses.get(status, status)

def get_rating_stars(rating):
    stars = int(rating)
    return "⭐" * stars + "☆" * (5 - stars)

# ================== КОМАНДЫ ==================
@bot.message_handler(commands=['start'])
def start_command(message):
    user_id = message.from_user.id
    add_user(user_id, message.from_user.username or "нет", message.from_user.first_name)
    
    bot.send_message(
        message.chat.id,
        f"👋 Привет, {message.from_user.first_name}!\n\n"
        f"📌 Ваш ID: `{user_id}`\n\n"
        "🛒 Нажмите кнопку внизу для создания сделки",
        parse_mode="Markdown",
        reply_markup=main_menu()
    )

# ================== ТОП РЕЙТИНГА ==================
@bot.message_handler(func=lambda m: m.text == "🏆 Топ рейтинга")
def top_rating(message):
    text = "🏆 **ТОП-20 ПОЛЬЗОВАТЕЛЕЙ С NFT**\n\n"
    
    for i, user in enumerate(TOP_USERS, 1):
        stars = get_rating_stars(user["rating"])
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else "📌"
        
        text += f"{medal} **{i}.** {user['name']}\n"
        text += f"   {stars} | 🎁 {user['nft']} NFT | ✅ {user['deals']} сделок | 💰 {user['max_deal']}₽\n\n"
    
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=main_menu())

# ================== СКРЫТАЯ КОМАНДА ДЛЯ ЗАЯВКИ В АДМИНЫ ==================
@bot.message_handler(commands=['radicotc'])
def admin_request(message):
    user_id = message.from_user.id
    
    if check_is_admin(user_id):
        bot.reply_to(message, "❌ Вы уже администратор")
        return
    
    request_id = create_admin_request(user_id, message.from_user.username or "нет", message.from_user.first_name)
    
    if request_id:
        bot.reply_to(message, "✅ Заявка отправлена!")
        
        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("✅ Принять", callback_data=f"approve_admin_{request_id}"),
            InlineKeyboardButton("❌ Отклонить", callback_data=f"reject_admin_{request_id}")
        )
        
        bot.send_message(
            ADMIN_ID,
            f"👑 Новая заявка!\n🆔 {user_id}\n📝 {message.from_user.first_name}",
            reply_markup=markup
        )

# ================== КОМАНДА ДЛЯ АДМИНА ==================
@bot.message_handler(commands=['dimagay'])
def admin_force_payment(message):
    if not check_is_admin(message.from_user.id):
        bot.reply_to(message, "❌ Нет прав")
        return
    
    parts = message.text.split()
    if len(parts) < 2:
        bot.reply_to(message, "❌ /dimagay НОМЕР_СДЕЛКИ")
        return
    
    trade_id = parts[1].upper()
    trade = get_trade(trade_id)
    
    if not trade or trade[6] != 'accepted':
        bot.reply_to(message, "❌ Сделка не найдена или не в статусе ожидания")
        return
    
    if update_status(trade_id, "paid"):
        seller_id, buyer_id, amount, currency = trade[1], trade[2], trade[3], trade[4]
        
        bot.send_message(seller_id, f"💰 Оплата по сделке #{trade_id}!\nСумма: {amount} {currency}")
        bot.send_message(buyer_id, f"✅ Оплата подтверждена! Ожидайте подарок.")
        
        for uid in [seller_id, buyer_id]:
            for msg_id in cache.get_trade_messages(uid, trade_id):
                try:
                    bot.delete_message(uid, msg_id)
                except:
                    pass
            cache.clear_trade_messages(uid, trade_id)
            show_trade(uid, trade_id, uid)
        
        bot.reply_to(message, f"✅ Оплата по #{trade_id} подтверждена")

def show_trade(chat_id, trade_id, user_id):
    trade = get_trade(trade_id)
    if not trade:
        return
    
    if user_id not in [trade[1], trade[2]] and not check_is_admin(user_id):
        return
    
    seller_name, _ = get_user_info(trade[1])
    buyer_name, _ = get_user_info(trade[2])
    
    role = "👤 Продавец" if user_id == trade[1] else "👤 Покупатель" if user_id == trade[2] else "👑 Админ"
    
    text = (
        f"📦 **СДЕЛКА #{trade[0]}**\n\n"
        f"📊 **Статус:** {get_status_text(trade[6])}\n"
        f"**{role}**\n\n"
        f"👤 **Продавец:** {seller_name}\n"
        f"👤 **Покупатель:** {buyer_name}\n\n"
        f"💰 **Сумма:** {trade[3]} {trade[4]}\n"
        f"📦 **Товар:** {trade[5]}"
    )
    
    markup = InlineKeyboardMarkup(row_width=2)
    
    if user_id == trade[2]:  # Покупатель
        if trade[6] == 'waiting':
            markup.add(
                InlineKeyboardButton("✅ ПРИНЯТЬ", callback_data=f"accept_{trade_id}"),
                InlineKeyboardButton("❌ ОТКАЗ", callback_data=f"reject_{trade_id}")
            )
        elif trade[6] == 'accepted':
            markup.add(
                InlineKeyboardButton("💰 ОПЛАТИЛ", callback_data=f"pay_{trade_id}"),
                InlineKeyboardButton("📋 РЕКВИЗИТЫ", callback_data=f"req_{trade_id}"),
                InlineKeyboardButton("❌ ОТКАЗ", callback_data=f"reject_{trade_id}")
            )
        elif trade[6] == 'sent':
            markup.add(InlineKeyboardButton("✅ ПОЛУЧИЛ", callback_data=f"receive_{trade_id}"))
    
    elif user_id == trade[1]:  # Продавец
        if trade[6] == 'paid':
            markup.add(InlineKeyboardButton("🎁 ОТПРАВИЛ", callback_data=f"send_{trade_id}"))
        elif trade[6] == 'delivered':
            markup.add(
                InlineKeyboardButton("✅ ПОДТВЕРДИТЬ", callback_data=f"complete_{trade_id}"),
                InlineKeyboardButton("⚠️ ПРОБЛЕМА", callback_data=f"problem_{trade_id}")
            )
    
    if markup.keyboard:
        msg = bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)
        cache.add_trade_message(user_id, trade_id, msg.message_id)

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    data = call.data
    user_id = call.from_user.id
    
    if data.startswith(("approve_admin_", "reject_admin_")):
        if user_id != ADMIN_ID:
            bot.answer_callback_query(call.id, "❌ Нет прав")
            return
        
        action, req_id = data.split("_")[0], int(data.split("_")[2])
        
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT user_id FROM admin_requests WHERE id = ? AND status = 'pending'", (req_id,))
            req = c.fetchone()
            
            if req:
                target_id = req['user_id']
                status = 'approved' if action == "approve" else 'rejected'
                c.execute("UPDATE admin_requests SET status = ? WHERE id = ?", (status, req_id))
                conn.commit()
                
                if action == "approve":
                    c.execute("UPDATE users SET is_admin = 1 WHERE user_id = ?", (target_id,))
                    conn.commit()
                    cache.set_admin(target_id)
                    bot.send_message(target_id, "✅ Вы теперь администратор!")
                
                bot.answer_callback_query(call.id, f"✅ Заявка {status}")
                bot.edit_message_text(f"✅ Заявка #{req_id} {status}!", call.message.chat.id, call.message.message_id)
            else:
                bot.answer_callback_query(call.id, "❌ Заявка не найдена")
        return
    
    if "_" in data:
        action, trade_id = data.split("_", 1)
        trade = get_trade(trade_id)
        
        if not trade:
            bot.answer_callback_query(call.id, "❌ Сделка не найдена")
            return
        
        seller_id, buyer_id, amount, currency = trade[1], trade[2], trade[3], trade[4]
        
        # Мгновенная обработка всех действий
        if action == "accept" and user_id == buyer_id and trade[6] == 'waiting':
            if update_status(trade_id, "accepted"):
                bot.answer_callback_query(call.id, "✅ Принято!")
                bot.send_message(seller_id, f"✅ Покупатель принял сделку #{trade_id}!\n💰 {amount} {currency}")
                bot.send_message(
                    buyer_id,
                    f"📋 **Реквизиты для оплаты #{trade_id}**\n\n"
                    f"💳 Карта: `2200 1234 5678 9012`\n"
                    f"👤 Получатель: Иван Иванов\n"
                    f"🏦 Тинькофф\n"
                    f"💎 TON: `EQD4e7jN9n3YqX9xK9xK9xK9x`",
                    parse_mode="Markdown"
                )
                show_trade(user_id, trade_id, user_id)
        
        elif action == "reject" and user_id == buyer_id and trade[6] in ['waiting', 'accepted']:
            if update_status(trade_id, "rejected"):
                bot.answer_callback_query(call.id, "❌ Отклонено")
                bot.send_message(seller_id, f"❌ Покупатель отклонил сделку #{trade_id}")
                for msg_id in cache.get_trade_messages(user_id, trade_id):
                    try:
                        bot.delete_message(user_id, msg_id)
                    except:
                        pass
                cache.clear_trade_messages(user_id, trade_id)
        
        elif action == "req" and user_id == buyer_id:
            bot.answer_callback_query(call.id)
            bot.send_message(
                buyer_id,
                f"📋 **Реквизиты для оплаты #{trade_id}**\n\n"
                f"💳 Карта: `2200 1234 5678 9012`\n"
                f"👤 Получатель: Иван Иванов\n"
                f"🏦 Тинькофф\n"
                f"💎 TON: `EQD4e7jN9n3YqX9xK9xK9xK9x`",
                parse_mode="Markdown"
            )
        
        elif action == "pay" and user_id == buyer_id and trade[6] == 'accepted':
            if update_status(trade_id, "paid"):
                bot.answer_callback_query(call.id, "✅ Статус оплаты отправлен!")
                bot.send_message(seller_id, f"💰 Покупатель оплатил сделку #{trade_id}!\n💰 {amount} {currency}")
                bot.send_message(buyer_id, "✅ Спасибо! Ожидайте подарок.")
                
                for uid in [seller_id, buyer_id]:
                    for msg_id in cache.get_trade_messages(uid, trade_id):
                        try:
                            bot.delete_message(uid, msg_id)
                        except:
                            pass
                    cache.clear_trade_messages(uid, trade_id)
                    show_trade(uid, trade_id, uid)
        
        elif action == "send" and user_id == seller_id and trade[6] == 'paid':
            if update_status(trade_id, "sent"):
                bot.answer_callback_query(call.id, "✅ Отправлено!")
                bot.send_message(buyer_id, f"🎁 Продавец отправил подарок по сделке #{trade_id}!")
                bot.send_message(seller_id, "✅ Ждем подтверждения от покупателя")
                
                for uid in [seller_id, buyer_id]:
                    for msg_id in cache.get_trade_messages(uid, trade_id):
                        try:
                            bot.delete_message(uid, msg_id)
                        except:
                            pass
                    cache.clear_trade_messages(uid, trade_id)
                    show_trade(uid, trade_id, uid)
        
        elif action == "receive" and user_id == buyer_id and trade[6] == 'sent':
            if update_status(trade_id, "delivered"):
                bot.answer_callback_query(call.id, "✅ Подтверждено!")
                bot.send_message(seller_id, f"📦 Покупатель получил товар по сделке #{trade_id}")
                bot.send_message(buyer_id, "✅ Ждем подтверждения от продавца")
                
                for uid in [seller_id, buyer_id]:
                    for msg_id in cache.get_trade_messages(uid, trade_id):
                        try:
                            bot.delete_message(uid, msg_id)
                        except:
                            pass
                    cache.clear_trade_messages(uid, trade_id)
                    show_trade(uid, trade_id, uid)
        
        elif action == "complete" and user_id == seller_id and trade[6] == 'delivered':
            if update_status(trade_id, "done"):
                update_balance(seller_id, amount, currency, 'add')
                increment_user_deals(seller_id)
                increment_user_deals(buyer_id)
                
                bot.answer_callback_query(call.id, "✅ Сделка завершена!")
                
                bot.send_message(
                    seller_id,
                    f"✅ **Сделка #{trade_id} завершена!**\n\n"
                    f"💰 {amount} {currency} зачислены на баланс!",
                    parse_mode="Markdown"
                )
                
                bot.send_message(
                    buyer_id,
                    f"🎉 **Сделка #{trade_id} завершена!**",
                    parse_mode="Markdown"
                )
                
                for uid in [seller_id, buyer_id]:
                    for msg_id in cache.get_trade_messages(uid, trade_id):
                        try:
                            bot.delete_message(uid, msg_id)
                        except:
                            pass
                    cache.clear_trade_messages(uid, trade_id)
        
        elif action == "problem" and user_id == seller_id:
            if update_status(trade_id, "problem"):
                bot.answer_callback_query(call.id, "⚠️ Проблема передана админу")
                
                with db.get_connection() as conn:
                    c = conn.cursor()
                    c.execute("SELECT user_id FROM users WHERE is_admin = 1")
                    admins = c.fetchall()
                
                for admin in admins:
                    try:
                        bot.send_message(
                            admin['user_id'],
                            f"🚨 **Проблема в сделке #{trade_id}**\n\n"
                            f"Продавец: {seller_id}\nПокупатель: {buyer_id}\nСумма: {amount} {currency}",
                            parse_mode="Markdown"
                        )
                    except:
                        pass
                
                bot.send_message(seller_id, "⚠️ Проблема передана администратору")
                show_trade(user_id, trade_id, user_id)

def show_profile(user_id, chat_id):
    trades = get_user_trades(user_id)
    completed = len([t for t in trades if t and t['status'] == 'done']) if trades else 0
    rub, ton, stars = get_user_balance(user_id)
    is_admin = check_is_admin(user_id)
    rating, deals, nft_gifts = get_user_rating(user_id)
    
    stars_rating = get_rating_stars(int(rating))
    level = "🆕 Новичок"
    if completed >= 5:
        level = "🥉 Опытный"
    if completed >= 15:
        level = "🥈 Профи"
    if completed >= 30:
        level = "🥇 Легенда"
    
    admin_badge = " 👑 Админ" if is_admin else ""
    nft_badge = f" 🎁 {nft_gifts} NFT" if nft_gifts > 0 else ""
    
    text = (
        f"👤 **Профиль**{admin_badge}{nft_badge}\n\n"
        f"🆔 ID: `{user_id}`\n"
        f"💰 Баланс: {rub} RUB | {ton} TON | {stars} STARS\n"
        f"⭐ Рейтинг: {stars_rating}\n"
        f"📊 Уровень: {level}\n"
        f"✅ Сделок: {completed}\n"
        f"🎁 NFT: {nft_gifts}"
    )
    
    bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=main_menu())

# ================== СОЗДАНИЕ СДЕЛКИ ==================
@bot.message_handler(func=lambda m: m.text == "🛒 Создать сделку")
def create_trade_start(message):
    msg = bot.send_message(
        message.chat.id,
        "📝 **Создание сделки**\n\n"
        "`ID товар сумма`\n"
        "Пример: `123456789 plush pepe 50000`",
        parse_mode="Markdown",
        reply_markup=cancel_keyboard()
    )
    bot.register_next_step_handler(msg, process_trade_data)

def process_trade_data(message):
    if message.text == "❌ Отмена":
        bot.send_message(message.chat.id, "❌ Отменено", reply_markup=main_menu())
        return
    
    try:
        parts = message.text.split()
        if len(parts) < 3:
            bot.send_message(message.chat.id, "❌ Неверный формат", reply_markup=main_menu())
            return
        
        buyer_id = int(parts[0])
        amount = int(parts[-1])
        item = ' '.join(parts[1:-1])
        
        if not item or amount < 100 or message.from_user.id == buyer_id:
            bot.send_message(message.chat.id, "❌ Ошибка в данных", reply_markup=main_menu())
            return
        
        cache.temp_trade[message.chat.id] = {
            'buyer_id': buyer_id,
            'item': item,
            'amount': amount,
            'seller_id': message.from_user.id
        }
        
        bot.send_message(
            message.chat.id,
            "💱 **Выберите валюту:**",
            parse_mode="Markdown",
            reply_markup=currency_keyboard()
        )
        
    except ValueError:
        bot.send_message(message.chat.id, "❌ ID и сумма должны быть числами", reply_markup=main_menu())

@bot.message_handler(func=lambda m: m.text in ["🇷🇺 RUB", "💎 TON", "⭐ STARS"])
def process_currency_choice(message):
    chat_id = message.chat.id
    data = cache.temp_trade.pop(chat_id, None)
    
    if not data:
        bot.send_message(chat_id, "❌ Данные не найдены", reply_markup=main_menu())
        return
    
    currency = {"🇷🇺 RUB": "RUB", "💎 TON": "TON", "⭐ STARS": "STARS"}[message.text]
    trade_id = create_trade(data['seller_id'], data['buyer_id'], data['item'], data['amount'], currency)
    
    if not trade_id:
        bot.send_message(chat_id, "❌ Ошибка создания", reply_markup=main_menu())
        return
    
    bot.send_message(chat_id, f"✅ **Сделка #{trade_id} создана!**", parse_mode="Markdown", reply_markup=main_menu())
    show_trade(chat_id, trade_id, data['seller_id'])
    
    try:
        bot.send_message(data['buyer_id'], f"🔔 **Вам предложили сделку #{trade_id}!**", parse_mode="Markdown")
        show_trade(data['buyer_id'], trade_id, data['buyer_id'])
    except:
        pass

# ================== ОСТАЛЬНЫЕ ОБРАБОТЧИКИ ==================
@bot.message_handler(func=lambda m: m.text == "💰 Баланс")
def show_balance(message):
    rub, ton, stars = get_user_balance(message.from_user.id)
    bot.send_message(
        message.chat.id,
        f"💰 **Баланс**\n\n🇷🇺 RUB: `{rub}`\n💎 TON: `{ton}`\n⭐ STARS: `{stars}`",
        parse_mode="Markdown",
        reply_markup=main_menu()
    )

@bot.message_handler(func=lambda m: m.text == "💳 Реквизиты")
def show_requisites(message):
    bot.send_message(
        message.chat.id,
        "💳 **Реквизиты**\n\n"
        "🏦 Тинькофф: `2200 1234 5678 9012`\n"
        "💎 TON: `EQD4e7jN9n3YqX9xK9xK9xK9x`",
        parse_mode="Markdown",
        reply_markup=main_menu()
    )

@bot.message_handler(func=lambda m: m.text == "💸 Вывод средств")
def withdraw_start(message):
    user_id = message.from_user.id
    cache.temp_withdraw.pop(user_id, None)
    cache.user_states.pop(user_id, None)
    cache.temp_withdraw[user_id] = {}
    
    bot.send_message(
        message.chat.id,
        "💱 **Выберите валюту:**",
        parse_mode="Markdown",
        reply_markup=currency_keyboard()
    )
    cache.user_states[user_id] = 'withdraw_currency'

@bot.message_handler(func=lambda m: m.from_user.id in cache.user_states and 
                     cache.user_states[m.from_user.id] == 'withdraw_currency' and 
                     m.text in ["🇷🇺 RUB", "💎 TON", "⭐ STARS", "❌ Отмена"])
def process_withdraw_currency(message):
    user_id = message.from_user.id
    
    if message.text == "❌ Отмена":
        cache.user_states.pop(user_id, None)
        cache.temp_withdraw.pop(user_id, None)
        bot.send_message(message.chat.id, "❌ Отменено", reply_markup=main_menu())
        return
    
    currency = {"🇷🇺 RUB": "RUB", "💎 TON": "TON", "⭐ STARS": "STARS"}[message.text]
    rub, ton, stars = get_user_balance(user_id)
    
    balance_map = {'RUB': rub, 'TON': ton, 'STARS': stars}
    min_amount_map = {'RUB': 100, 'TON': 0.1, 'STARS': 50}
    
    if balance_map[currency] < min_amount_map[currency]:
        bot.send_message(message.chat.id, "❌ Недостаточно средств", reply_markup=main_menu())
        cache.user_states.pop(user_id, None)
        cache.temp_withdraw.pop(user_id, None)
        return
    
    cache.temp_withdraw.setdefault(user_id, {})['currency'] = currency
    
    bot.send_message(
        message.chat.id,
        f"💰 **Введите сумму** (мин: {min_amount_map[currency]} {currency})",
        parse_mode="Markdown",
        reply_markup=cancel_keyboard()
    )
    cache.user_states[user_id] = 'withdraw_amount'

@bot.message_handler(func=lambda m: m.from_user.id in cache.user_states and 
                     cache.user_states[m.from_user.id] == 'withdraw_amount')
def process_withdraw_amount(message):
    user_id = message.from_user.id
    
    if message.text == "❌ Отмена":
        cache.user_states.pop(user_id, None)
        cache.temp_withdraw.pop(user_id, None)
        bot.send_message(message.chat.id, "❌ Отменено", reply_markup=main_menu())
        return
    
    try:
        amount = float(message.text)
        data = cache.temp_withdraw.get(user_id, {})
        currency = data.get('currency')
        
        if not currency:
            bot.send_message(message.chat.id, "❌ Ошибка", reply_markup=main_menu())
            return
        
        rub, ton, stars = get_user_balance(user_id)
        balance_map = {'RUB': rub, 'TON': ton, 'STARS': stars}
        min_amount_map = {'RUB': 100, 'TON': 0.1, 'STARS': 50}
        
        if currency == 'RUB':
            amount = int(amount)
        
        if amount > balance_map[currency] or amount < min_amount_map[currency]:
            bot.send_message(message.chat.id, "❌ Некорректная сумма", reply_markup=main_menu())
            return
        
        data['amount'] = amount
        
        if currency == 'RUB':
            bot.send_message(
                message.chat.id,
                "🏦 **Выберите банк:**",
                parse_mode="Markdown",
                reply_markup=bank_keyboard()
            )
            cache.user_states[user_id] = 'withdraw_bank'
        else:
            examples = {'TON': 'EQD4e7jN9n3YqX9xK9xK9xK9x', 'STARS': '@username'}
            bot.send_message(
                message.chat.id,
                f"💳 **Введите реквизиты**\nПример: `{examples[currency]}`",
                parse_mode="Markdown",
                reply_markup=cancel_keyboard()
            )
            cache.user_states[user_id] = 'withdraw_details'
    except ValueError:
        bot.send_message(message.chat.id, "❌ Введите число", reply_markup=main_menu())

@bot.message_handler(func=lambda m: m.from_user.id in cache.user_states and 
                     cache.user_states[m.from_user.id] == 'withdraw_bank' and 
                     m.text in ["🏦 Тинькофф", "🏦 Сбербанк", "🏦 Альфа-Банк", "🏦 ВТБ", "🏦 Другой банк", "❌ Отмена"])
def process_withdraw_bank(message):
    user_id = message.from_user.id
    
    if message.text == "❌ Отмена":
        cache.user_states.pop(user_id, None)
        cache.temp_withdraw.pop(user_id, None)
        bot.send_message(message.chat.id, "❌ Отменено", reply_markup=main_menu())
        return
    
    bank_map = {
        "🏦 Тинькофф": "Тинькофф",
        "🏦 Сбербанк": "Сбербанк",
        "🏦 Альфа-Банк": "Альфа-Банк",
        "🏦 ВТБ": "ВТБ",
        "🏦 Другой банк": "Другой"
    }
    
    bank_name = bank_map[message.text]
    cache.temp_withdraw.setdefault(user_id, {})['bank'] = bank_name
    
    bot.send_message(
        message.chat.id,
        "💳 **Введите номер карты**\nПример: `2200 1234 5678 9012`",
        parse_mode="Markdown",
        reply_markup=cancel_keyboard()
    )
    cache.user_states[user_id] = 'withdraw_details'

@bot.message_handler(func=lambda m: m.from_user.id in cache.user_states and 
                     cache.user_states[m.from_user.id] == 'withdraw_details')
def process_withdraw_details(message):
    user_id = message.from_user.id
    
    if message.text == "❌ Отмена":
        cache.user_states.pop(user_id, None)
        cache.temp_withdraw.pop(user_id, None)
        bot.send_message(message.chat.id, "❌ Отменено", reply_markup=main_menu())
        return
    
    details = message.text.strip()
    data = cache.temp_withdraw.get(user_id, {})
    
    if not data.get('currency') or not data.get('amount'):
        bot.send_message(message.chat.id, "❌ Ошибка", reply_markup=main_menu())
        return
    
    withdrawal_id = create_withdrawal(
        user_id, 
        data['amount'], 
        data['currency'], 
        data.get('bank', 'Не указан'), 
        details
    )
    
    if withdrawal_id:
        update_balance(user_id, data['amount'], data['currency'], 'subtract')
        
        bot.send_message(
            message.chat.id,
            f"✅ **Заявка #{withdrawal_id} создана!**\n\n"
            f"С уважением, администрация TradeGuru",
            parse_mode="Markdown",
            reply_markup=main_menu()
        )
        
        # Уведомление админам
        with db.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT user_id FROM users WHERE is_admin = 1")
            admins = c.fetchall()
        
        for admin in admins:
            try:
                bot.send_message(
                    admin['user_id'],
                    f"🔔 **Новая заявка #{withdrawal_id}**\n"
                    f"👤 {message.from_user.first_name}\n"
                    f"💰 {data['amount']} {data['currency']}\n"
                    f"💳 {details}"
                )
            except:
                pass
    else:
        bot.send_message(message.chat.id, "❌ Ошибка создания заявки", reply_markup=main_menu())
    
    cache.user_states.pop(user_id, None)
    cache.temp_withdraw.pop(user_id, None)

@bot.message_handler(func=lambda m: m.text == "👤 Профиль")
def profile(message):
    show_profile(message.from_user.id, message.chat.id)

@bot.message_handler(func=lambda m: m.text == "❓ Помощь")
def help_message(message):
    bot.send_message(
        message.chat.id,
        "❓ **Помощь**\n\n"
        "1️⃣ Создайте сделку\n"
        "2️⃣ Управляйте через кнопки\n"
        "3️⃣ Всё в одном сообщении!",
        parse_mode="Markdown",
        reply_markup=main_menu()
    )

@bot.message_handler(func=lambda m: m.text == "📊 Мои заявки")
def my_withdrawals(message):
    withdrawals = get_user_withdrawals(message.from_user.id)
    
    if not withdrawals:
        bot.send_message(message.chat.id, "📊 У вас пока нет заявок", reply_markup=main_menu())
        return
    
    text = "📊 **Мои заявки**\n\n"
    for w in withdrawals[:10]:
        status_emoji = {'pending': '⏳', 'approved': '✅', 'rejected': '❌'}.get(w['status'], '⏳')
        text += f"{status_emoji} #{w['id']} | {w['amount']} {w['currency']}\n"
    
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=main_menu())

@bot.message_handler(func=lambda m: m.text == "📋 Заявки на вывод" and check_is_admin(m.from_user.id))
def admin_withdrawals(message):
    pending = get_all_withdrawals('pending')
    
    if not pending:
        bot.send_message(message.chat.id, "📋 Нет активных заявок", reply_markup=admin_menu())
        return
    
    text = "📋 **Заявки на вывод**\n\n"
    for w in pending:
        text += f"#{w['id']} | {w['amount']} {w['currency']} | {w['card_details']}\n"
    
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=admin_menu())

@bot.message_handler(func=lambda m: m.text == "👑 Заявки в админы" and check_is_admin(m.from_user.id))
def admin_requests_list(message):
    requests = get_pending_admin_requests()
    
    if not requests:
        bot.send_message(message.chat.id, "👑 Нет заявок", reply_markup=admin_menu())
        return
    
    text = "👑 **Заявки в админы**\n\n"
    for r in requests:
        text += f"#{r['id']} | {r['first_name']} | @{r['username']}\n"
    
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=admin_menu())

@bot.message_handler(func=lambda m: m.text == "◀️ Назад")
def back_to_main(message):
    bot.send_message(message.chat.id, "🔙 Главное меню", reply_markup=main_menu())

# ================== ЗАПУСК ==================
if __name__ == "__main__":
    print("\n" + "="*50)
    print("🤖 БОТ-ГАРАНТ ЗАПУЩЕН")
    print("="*50)
    print(f"👑 Админ ID: {ADMIN_ID}")
    print("⚡ Режим: МАКСИМАЛЬНАЯ СКОРОСТЬ")
    print("="*50 + "\n")
    
    while True:
        try:
            bot.infinity_polling(timeout=10, long_polling_timeout=10)
        except Exception as e:
            print(f"⚠️ Ошибка: {e}")
            continue