import os
import re
import json
import time
import uuid
import glob
import random
import threading
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
import urllib3
import garminconnect
from flask import Flask, request

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===================== НАСТРОЙКИ (из env) =====================
GARMIN_EMAIL = os.getenv("GARMIN_EMAIL", "")
GARMIN_PASSWORD = os.getenv("GARMIN_PASSWORD", "")
GIGACHAT_AUTH_KEY = os.getenv("GIGACHAT_AUTH_KEY", "")
GIGACHAT_MODEL = os.getenv("GIGACHAT_MODEL", "GigaChat-2")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ADMIN_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", ""))
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GIST_ID = os.getenv("GIST_ID", "")
TZ_NAME = os.getenv("TZ_NAME", "Europe/Moscow")
WEBHOOK_BASE = os.getenv("WEBHOOK_BASE", "https://garmin-bot-cd1p.onrender.com")
TZ = ZoneInfo(TZ_NAME)
PORT = int(os.getenv("PORT", "10000"))

WATER_HOURS = [9, 12, 15, 18, 21]
GARMIN_CHECK_HOURS = [8, 11, 14, 18, 22]
EVENING_HOUR, EVENING_MIN = 20, 30
BASE_WATER = 2000

DAY_NAMES = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
DAY_FULL = {"ПН": "понедельник", "ВТ": "вторник", "СР": "среда", "ЧТ": "четверг",
            "ПТ": "пятница", "СБ": "суббота", "ВС": "воскресенье"}

WORKOUT_TYPES = {
    "Отдых": {"emoji": "🛌", "pace_key": None, "hr_key": None},
    "Восстановительный": {"emoji": "🟦", "pace_key": "recovery", "hr_key": "recovery"},
    "Бег легко": {"emoji": "🟢", "pace_key": "easy", "hr_key": "easy"},
    "Длительный": {"emoji": "🏃", "pace_key": "long", "hr_key": "long"},
    "Темповый": {"emoji": "🟠", "pace_key": "tempo", "hr_key": "tempo"},
    "Интервалы": {"emoji": "🔴", "pace_key": "interval", "hr_key": "interval"},
    "Горки": {"emoji": "🏔", "pace_key": "hill", "hr_key": "hill"},
    "Ходьба": {"emoji": "🚶", "pace_key": None, "hr_key": "walk"},
    "Силовая": {"emoji": "💪", "pace_key": None, "hr_key": None},
    "Кардио": {"emoji": "🚴", "pace_key": None, "hr_key": "cardio"},
}

QUALITY_TYPES = ["Интервалы", "Темповый", "Горки"]
QUALITY_INSTRUMENTAL = {"Интервалы": "интервалами", "Темповый": "темповой работой", "Горки": "горками"}
RUN_TYPES = ["Бег легко", "Восстановительный", "Длительный", "Темповый", "Интервалы", "Горки"]

SBU_EXERCISES = [
    "захлёсты голени", "высокое бедро", "олений бег", "прыжки на одной ноге",
    "скакания", "многоскоки", "бег приставными шагами", "ускорения с пятки"
]

SYNONYMS = {
    "Отдых": ["отдых", "выходной", "не бегаю", "пропуск", "ничего", "отдыхаю", "пропускаю"],
    "Восстановительный": ["восстановительный", "восстанов", "спокойный"],
    "Бег легко": ["легкий бег", "лёгкий бег", "лёгкий", "easy", "спокойный бег"],
    "Длительный": ["длительная", "длительный", "лонг", "long"],
    "Темповый": ["темповая", "темп", "порог", "threshold", "темповый"],
    "Интервалы": ["интервалы", "повторки", "intervals", "интервальная"],
    "Горки": ["горки", "в гору", "hill", "горная"],
    "Ходьба": ["ходьба", "прогулка", "walk", "погулять", "шагом"],
    "Силовая": ["силовая", "качалка", "офп", "strength"],
    "Кардио": ["кардио", "аэробная"],
}

CALORIE_COMPARISONS = [
    (("большой бургер", "больших бургера", "больших бургеров"), 600, "🍔"),
    (("кусок пиццы «Маргарита»", "куска пиццы «Маргарита»", "кусков пиццы «Маргарита»"), 280, "🍕"),
    (("порция пасты карбонара", "порции пасты карбонара", "порций пасты карбонара"), 650, "🍝"),
    (("шоколадный батончик Snickers", "шоколадных батончика Snickers", "шоколадных батончиков Snickers"), 280, "🍫"),
    (("чашка кофе с молоком и сахаром", "чашки кофе с молоком и сахаром", "чашек кофе с молоком и сахаром"), 180, "☕"),
    (("стакан колы", "стакана колы", "стаканов колы"), 110, "🥤"),
    (("порция картошки фри", "порции картошки фри", "порций картошки фри"), 380, "🍟"),
    (("кусок торта «Наполеон»", "куска торта «Наполеон»", "кусков торта «Наполеон»"), 400, "🍰"),
    (("литр пива", "литра пива", "литров пива"), 440, "🍺"),
    (("пачка чипсов", "пачки чипсов", "пачек чипсов"), 800, "🥔"),
    (("порция мороженого", "порции мороженого", "порций мороженого"), 220, "🍦"),
    (("хот-дог", "хот-дога", "хот-догов"), 320, "🌭"),
    (("порция жареной курицы", "порции жареной курицы", "порций жареной курицы"), 450, "🍗"),
    (("пончик с глазурью", "пончика с глазурью", "пончиков с глазурью"), 280, "🍩"),
    (("бутерброд с колбасой и маслом", "бутерброда с колбасой и маслом", "бутербродов с колбасой и маслом"), 300, "🥪"),
    (("эклер", "эклера", "эклеров"), 220, "🥖"),
]

STRENGTH_PROGRAMS = {
    "dumbbells": [
        {"name": "Силовая A (верх + кор)", "exercises": [
            ("Жим гантелей лёжа", "3×10", "Локти под 45°, опускай до касания грудью."),
            ("Тяга гантели в наклоне", "3×10 на руку", "Спина прямая, тяни к поясу, своди лопатки."),
            ("Жим гантелей сидя", "3×10", "Не прогибай поясницу, жми вверх."),
            ("Сгибание на бицепс", "3×12", "Локти прижаты, не раскачивайся."),
            ("Планка", "3×45 сек", "Кор: тело как струна, не прогибай поясницу."),
            ("Супермен", "3×12", "Кор: поднимай руки и ноги, держи 2 сек."),
        ]},
        {"name": "Силовая B (верх + кор)", "exercises": [
            ("Махи гантелями в стороны", "3×12", "Локти чуть согнуты, поднимай до параллели."),
            ("Тяга двух гантелей в наклоне", "3×10", "Спина параллельна полу, тяни к поясу."),
            ("Французский жим", "3×12", "Локти смотрят в потолок, гантель за голову."),
            ("Молотки на бицепс", "3×12", "Ладони развёрнуты друг к другу, локти неподвижны."),
            ("Боковая планка", "3×30 сек на сторону", "Кор: таз не провисает, тело в линию."),
            ("Велосипед", "3×20", "Кор: локоть к противоположному колену."),
        ]},
        {"name": "Силовая C (верх + кор)", "exercises": [
            ("Жим гантелей стоя", "3×10", "Пресс напряжён, не отклоняйся назад."),
            ("Тяга гантели к поясу одной рукой", "3×12 на руку", "Корпус неподвижен, тяни локтем."),
            ("Разгибание на трицепс из-за головы", "3×12", "Плечо неподвижно, разгибай до конца."),
            ("Махи гантелями в наклоне", "3×12", "Спина ровная, поднимай руки в стороны."),
            ("Скручивания с гантелью на груди", "3×15", "Кор: не тяни шею, работай прессом."),
            ("Птица-собака", "3×10 на сторону", "Кор: держи равновесие, спина ровная."),
        ]},
        {"name": "Силовая D (верх + кор)", "exercises": [
            ("Жим гантелей лёжа узким хватом", "3×10", "Локти ближе к корпусу, акцент на трицепс."),
            ("Тяга в наклоне обратным хватом", "3×10", "Ладони вперёд, тяни к поясу."),
            ("Жим Арнольда", "3×10", "Разворачивай ладони при подъёме, без рывков."),
            ("Подъём на бицепс сидя", "3×12", "Спина прямая, работай только руками."),
            ("Мёртвый жук с гантелью", "3×12", "Кор: поясница прижата, двигайся медленно."),
            ("Планка с подъёмом руки", "3×10 на сторону", "Кор: таз неподвижен."),
        ]},
    ],
    "bands": [
        {"name": "Силовая A (верх + кор)", "exercises": [
            ("Отжимания", "3×12", "Локти под 45°, тело как струна."),
            ("Тяга резинки к поясу", "3×15", "Своди лопатки, не горбись."),
            ("Жим резинки стоя", "3×12", "Нога на резинке, жми вверх без рывков."),
            ("Сгибание резинки на бицепс", "3×12", "Локти прижаты к телу."),
            ("Планка", "3×45 сек", "Кор: тело как струна."),
            ("Супермен", "3×12", "Кор: держи 2 сек в верхней точке."),
        ]},
        {"name": "Силовая B (верх + кор)", "exercises": [
            ("Отжимания узким хватом", "3×10", "Руки под грудью, акцент на трицепс."),
            ("Тяга резинки одной рукой", "3×12 на руку", "Корпус неподвижен, тяни локтем."),
            ("Разгибание резинки на трицепс", "3×12", "Плечо неподвижно, разгибай до конца."),
            ("Махи резинкой в стороны", "3×12", "Поднимай до параллели, без рывков."),
            ("Боковая планка", "3×30 сек на сторону", "Кор: тело в линию."),
            ("Велосипед", "3×20", "Кор: локоть к противоположному колену."),
        ]},
        {"name": "Силовая C (верх + кор)", "exercises": [
            ("Жим резинки от груди", "3×12", "Своди лопатки в конце движения."),
            ("Тяга резинки сверху вниз", "3×12", "Локти вниз и назад, как на блочном тренажёре."),
            ("Разгибание резинки из-за головы", "3×12", "Локти смотрят в потолок."),
            ("Сгибание резинки молотом", "3×12", "Ладони развёрнуты, локти прижаты."),
            ("Скручивания", "3×15", "Кор: не тяни шею руками."),
            ("Птица-собака", "3×10 на сторону", "Кор: спина ровная, держи равновесие."),
        ]},
        {"name": "Силовая D (верх + кор)", "exercises": [
            ("Отжимания с резинкой на спине", "3×10", "Резинка добавляет сопротивление в верхней точке."),
            ("Тяга резинки к поясу сидя", "3×15", "Спина прямая, тяни к низу живота."),
            ("Жим резинки одной рукой стоя", "3×10 на руку", "Корпус не разворачивай."),
            ("Махи резинкой перед собой", "3×12", "Поднимай до уровня плеч, медленно опускай."),
            ("Мёртвый жук", "3×12", "Кор: поясница прижата к полу."),
            ("Планка с подъёмом руки", "3×10 на сторону", "Кор: таз неподвижен."),
        ]},
    ],
    "bodyweight": [
        {"name": "Силовая A (верх + кор)", "exercises": [
            ("Отжимания классические", "3×12", "Локти под 45°, тело как струна."),
            ("Обратные отжимания от стула", "3×10", "Локти назад, не разводи в стороны."),
            ("Супермен", "3×12", "Поднимай руки и ноги, держи 2 сек."),
            ("Планка с подъёмом руки", "3×10 на сторону", "Не раскачивай таз."),
            ("Скручивания", "3×20", "Кор: не тяни шею руками."),
            ("Велосипед", "3×20", "Кор: локоть к противоположному колену."),
        ]},
        {"name": "Силовая B (верх + кор)", "exercises": [
            ("Отжимания узким хватом", "3×10", "Руки под грудью, акцент на трицепс."),
            ("Отжимания домиком", "3×8", "Таз высоко, голова опускается между рук."),
            ("Обратные отжимания с прямыми ногами", "3×12", "Ноги на стуле, амплитуда полная."),
            ("Супермен с задержкой", "3×10", "Держи 3 сек в верхней точке."),
            ("Боковая планка", "3×30 сек на сторону", "Кор: тело в линию."),
            ("Мёртвый жук", "3×12", "Кор: поясница прижата, двигайся медленно."),
        ]},
        {"name": "Силовая C (верх + кор)", "exercises": [
            ("Отжимания широким хватом", "3×10", "Грудь почти касается пола."),
            ("Планка-переходы", "3×10", "С локтей на ладони, таз неподвижен."),
            ("Отжимания с узкой постановкой с колен", "3×12", "Для добивки трицепса, без прогиба."),
            ("Супермен поочерёдно", "3×12", "Противоположные рука и нога, держи 1 сек."),
            ("Птица-собака", "3×10 на сторону", "Кор: спина ровная."),
            ("Скручивания с поворотом", "3×16", "Кор: локоть к противоположному колену."),
        ]},
        {"name": "Силовая D (верх + кор)", "exercises": [
            ("Отжимания с паузой внизу", "3×8", "Пауза 2 сек у пола, взрывной подъём."),
            ("Обратные отжимания с прямыми ногами", "3×10", "Опускайся медленно, 3 сек вниз."),
            ("Планка с подъёмом руки и ноги", "3×8 на сторону", "Держи равновесие, таз ровно."),
            ("Супермен с задержкой 3 сек", "3×8", "Максимальное напряжение в верхней точке."),
            ("Планка", "3×60 сек", "Кор: тело как струна."),
            ("Велосипед медленный", "3×16", "Кор: 3 сек на каждое движение."),
        ]},
    ],
}

CARDIO_PROGRAMS = [
    {"name": "Круговое кардио", "lines": [
        "4 круга, отдых между кругами 90 сек",
        "Скакалка или прыжки на месте — 60 сек",
        "Высокие колени — 30 сек",
        "Захлёсты голени — 30 сек",
        "Планка-прыжки — 12 раз",
    ]},
    {"name": "Интервалы на месте", "lines": [
        "15 отрезков по схеме 30 сек быстро / 30 сек медленно",
        "Быстро: прыжки с хлопком над головой",
        "Быстро (вариант): быстрый шаг на месте с высоким коленом",
        "Медленно: спокойный шаг на месте",
    ]},
    {"name": "Пирамида", "lines": [
        "Схема повторений: 10-20-30-40-30-20-10",
        "Прыжки на месте",
        "Высокие колени",
        "Захлёсты голени",
        "Отдых 60 сек после каждого уровня",
    ]},
    {"name": "Кардио на коврике", "lines": [
        "5 кругов, отдых между кругами 60 сек",
        "Велосипед лёжа — 40 сек",
        "Мёртвый жук в быстром темпе — 20 раз",
        "Планка с поочерёдным подъёмом руки и ноги — 16 раз",
        "Ножницы лёжа — 30 сек",
    ]},
]

DEFAULT_WEEK_STRUCTURE = [
    {"day": "ПН", "type": "Силовая", "duration": (40, 60)},
    {"day": "ВТ", "type": "Восстановительный", "duration": (40, 50)},
    {"day": "СР", "type": "QUALITY", "duration": (50, 70)},
    {"day": "ЧТ", "type": "Силовая", "duration": (40, 60)},
    {"day": "ПТ", "type": "Бег легко", "duration": (40, 50)},
    {"day": "СБ", "type": "Кардио", "duration": (20, 40)},
    {"day": "ВС", "type": "Длительный", "duration": (60, 90)},
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_STATE = os.path.join(BASE_DIR, "state.json")
TOKEN_DIR = os.path.join(tempfile.gettempdir(), "garmin_tokens")
GIST_URL = "https://api.github.com/gists/" + GIST_ID
LOCK = threading.Lock()

DEFAULT_STATE = {"users": {}}
STATE = {}


def now():
    return datetime.now(TZ)


def today():
    return now().strftime("%Y-%m-%d")


def week_key():
    y, w, _ = now().isocalendar()
    return str(y) + "-W" + str(w).zfill(2)


def dur_text(minutes):
    m = int(round(minutes or 0))
    if m >= 60:
        return str(m // 60) + " ч " + str(m % 60).zfill(2) + " мин"
    return str(m) + " мин"


def mmss(seconds):
    s = int(round(seconds or 0))
    return str(s // 60) + ":" + str(s % 60).zfill(2)


def sec_to_pace(x):
    x = int(round(x))
    return str(x // 60) + ":" + str(x % 60).zfill(2)


def plural(n, one, few, many):
    n = abs(int(n)) % 100
    n1 = n % 10
    if 10 < n < 20:
        return many
    if 1 < n1 < 5:
        return few
    if n1 == 1:
        return one
    return many


def comparison_text(comparisons, with_emoji=True):
    parts = []
    for forms, count, emoji in comparisons:
        word = plural(count, forms[0], forms[1], forms[2])
        parts.append(str(count) + " " + word + (" " + emoji if with_emoji else ""))
    return " или ".join(parts)


# ===================== ХРАНИЛИЩЕ =====================
def use_gist():
    return bool(GIST_ID and GITHUB_TOKEN)


def gh_headers():
    return {"Authorization": "Bearer " + GITHUB_TOKEN, "Accept": "application/vnd.github+json"}


def load_state():
    global STATE
    data = {}
    try:
        if use_gist():
            r = requests.get(GIST_URL, headers=gh_headers(), timeout=30)
            r.raise_for_status()
            files = r.json().get("files", {})
            if "state.json" in files:
                data = json.loads(files["state.json"].get("content") or "{}")
        elif os.path.exists(LOCAL_STATE):
            with open(LOCAL_STATE, encoding="utf-8") as f:
                data = json.load(f)
    except Exception as e:
        print("Загрузка состояния:", e)
    base = json.loads(json.dumps(DEFAULT_STATE))
    if isinstance(data, dict):
        if "users" in data:
            base["users"].update(data["users"])
        else:
            base.update(data)
    STATE = base
    print("Хранилище:", "GitHub Gist" if use_gist() else "локальный файл")


def save_state():
    with LOCK:
        content = json.dumps(STATE, ensure_ascii=False, indent=2)
        if use_gist():
            for attempt in range(3):
                try:
                    r = requests.patch(GIST_URL, headers=gh_headers(),
                                       json={"files": {"state.json": {"content": content}}}, timeout=30)
                    r.raise_for_status()
                    return
                except Exception as e:
                    print("Сохранение в Gist", attempt + 1, ":", e)
                    time.sleep(3)
        else:
            try:
                with open(LOCAL_STATE, "w", encoding="utf-8") as f:
                    f.write(content)
            except Exception as e:
                print("Сохранение файла:", e)


def get_user(chat_id):
    chat_id = str(chat_id)
    if chat_id not in STATE["users"]:
        STATE["users"][chat_id] = {
            "profile": {"name": "", "goal": "", "inventory": [], "priority": "верх+кор",
                        "level": "начинающий", "strength_weeks": 0},
            "garmin_credentials": None,
            "week_structure": None,
            "runs": [], "rhr_hist": [],
            "water": {"date": "", "amount": 0, "target": BASE_WATER},
            "water_history": [],
            "plan_week": {}, "plan_backup": {},
            "recovery": {}, "vars": {},
            "water_sent": [], "garmin_done": [], "morning_done": [], "plan_done": [], "eve_done": [],
            "processed": [], "garmin_tokens": {},
            "last_check": "", "last_error": "",
            "last_quality": None, "race_mode": None, "race_date": None,
            "weekly_history": [], "monthly_history": [],
            "weekly_report_sent": None, "monthly_report_sent": None,
            "onboarding_done": False,
        }
        save_state()
    return STATE["users"][chat_id]


# ===================== TELEGRAM =====================
def tg_api(method, payload):
    try:
        r = requests.post("https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/" + method,
                          json=payload, timeout=30)
        data = r.json()
        if not data.get("ok"):
            print("Telegram", method, ":", str(data)[:200])
        return data
    except Exception as e:
        print("Telegram", method, ":", e)
        return {}


def send_telegram(text, chat_id=None, reply_markup=None):
    chat_id = chat_id or ADMIN_CHAT_ID
    text = str(text)
    parts = [text[i:i + 3500] for i in range(0, len(text), 3500)] or ["(пусто)"]
    for i, part in enumerate(parts):
        payload = {"chat_id": chat_id, "text": part}
        if reply_markup and i == len(parts) - 1:
            payload["reply_markup"] = reply_markup
        tg_api("sendMessage", payload)


def send_photo(chat_id, photo_path, caption=None):
    try:
        with open(photo_path, "rb") as f:
            data = {"chat_id": chat_id}
            if caption:
                data["caption"] = caption
            r = requests.post("https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendPhoto",
                              files={"photo": f}, data=data, timeout=60)
            if not r.json().get("ok"):
                print("Telegram sendPhoto:", r.text[:200])
                return False
            return True
    except Exception as e:
        print("Telegram sendPhoto:", e)
        return False


def edit_telegram(chat_id, message_id, text):
    tg_api("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": str(text)[:3500]})


MENU = [
    ("start", "Запуск"),
    ("tomorrow", "Что завтра"),
    ("my_goal", "Моя цель"),
    ("water", "Количество воды"),
    ("week", "План на неделю"),
    ("newweek", "Пересобрать неделю"),
    ("set_structure", "Задать структуру недели"),
    ("garmin_status", "Статус Garmin"),
    ("status", "Диагностика"),
    ("help", "Все команды"),
]


def set_menu():
    tg_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in MENU]})


# ===================== GIGACHAT =====================
_giga = {"token": None, "exp": 0}

SYSTEM = ("Ты опытный беговой тренер. Отвечай на русском. "
          "НЕ используй markdown. Каждый раздел начинай с эмодзи и ЗАГЛАВНЫХ. "
          "Пункты начинай с •. Пиши коротко. Используй ТОЛЬКО переданные цифры.")


def get_gigachat_token():
    if _giga["token"] and time.time() < _giga["exp"] - 60:
        return _giga["token"]
    try:
        r = requests.post("https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
                          headers={"Content-Type": "application/x-www-form-urlencoded",
                                   "Accept": "application/json",
                                   "RqUID": str(uuid.uuid4()),
                                   "Authorization": "Basic " + GIGACHAT_AUTH_KEY},
                          data={"scope": "GIGACHAT_API_PERS"}, timeout=30, verify=False)
        r.raise_for_status()
        d = r.json()
        _giga["token"] = d["access_token"]
        exp = d.get("expires_at", 0)
        _giga["exp"] = exp / 1000 if exp else time.time() + 1500
        return _giga["token"]
    except Exception as e:
        print("Токен GigaChat:", e)
        return None


def ask_gigachat(prompt, system=SYSTEM):
    token = get_gigachat_token()
    if not token:
        return "❌ Нет связи с GigaChat."
    try:
        r = requests.post("https://api.giga.chat/v1/chat/completions",
                          headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
                          json={"model": GIGACHAT_MODEL,
                                "messages": [{"role": "system", "content": system},
                                             {"role": "user", "content": prompt}],
                                "temperature": 0.5},
                          timeout=180, verify=False)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        return "❌ Ошибка GigaChat: " + str(e)


def clean_text(t):
    t = str(t).replace("**", "").replace("###", "").replace("##", "").replace("#", "")
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# ===================== РАСЧЁТ ТЕМПОВ И ПУЛЬСА =====================
def linear_regression(xs, ys):
    n = len(xs)
    if n < 3:
        return None, None, 0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    den = sum((xs[i] - mx) ** 2 for i in range(n))
    if den == 0:
        return None, None, 0
    slope = num / den
    intercept = my - slope * mx
    ss_res = sum((ys[i] - (slope * xs[i] + intercept)) ** 2 for i in range(n))
    ss_tot = sum((ys[i] - my) ** 2 for i in range(n))
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0
    return slope, intercept, r2


def build_hr_zones(hr_max, hr_rest, easy_center):
    return {
        "recovery": (128, 136),
        "easy": (135, 142),
        "long": (135, 145),
        "cardio": (125, 140),
        "walk": (90, 120),
        "tempo": (150, 165),
        "hill": (166, 180),
        "interval": (165, 180),
    }


def get_baselines(user):
    runs = user.get("runs") or []
    data = [(r["hr"], r["pace_sec"]) for r in runs
            if r.get("type") == "Бег" and isinstance(r.get("hr"), (int, float))
            and r.get("pace_sec") and r["hr"] > 60]

    hr_max = 0
    mx = [r.get("hrmax") for r in runs if isinstance(r.get("hrmax"), (int, float)) and r.get("hrmax") > 120]
    if mx:
        hr_max = int(max(mx))

    hr_rest = 0
    hist = user.get("rhr_hist") or []
    if hist:
        hr_rest = int(hist[-1].get("v") or 0)

    all_hrs = [r["hr"] for r in runs if isinstance(r.get("hr"), (int, float)) and r["hr"] > 60]
    median_hr = sorted(all_hrs)[len(all_hrs) // 2] if all_hrs else 0

    easy_center = 0
    run_paces = [r["pace_sec"] for r in runs if r.get("type") == "Бег" and r.get("pace_sec")]
    if run_paces:
        pace_med = sorted(run_paces)[len(run_paces) // 2]
        slow_hrs = [r["hr"] for r in runs
                    if r.get("type") == "Бег" and isinstance(r.get("hr"), (int, float))
                    and r.get("pace_sec") and r["pace_sec"] >= pace_med]
        if slow_hrs:
            easy_center = sorted(slow_hrs)[len(slow_hrs) // 2]
    if not easy_center:
        easy_center = median_hr

    result = {"easy": 0, "tempo": 0, "interval": 0, "long": 0, "hill": 0, "recovery": 0,
              "hr_max": hr_max, "hr_rest": hr_rest, "count": len(runs),
              "method": "нет данных", "r2": 0,
              "hr_zones": build_hr_zones(hr_max, hr_rest, easy_center)}

    if len(data) < 3:
        result["method"] = "мало данных (" + str(len(data)) + " точек)"
        return result

    data.sort()
    hr_values = [d[0] for d in data]
    pace_values = [d[1] for d in data]

    if max(hr_values) - min(hr_values) < 15:
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        result.update({
            "easy": median_pace, "tempo": median_pace - 20, "interval": median_pace - 35,
            "long": median_pace + 15, "hill": median_pace - 30, "recovery": median_pace + 30,
            "method": "медианная регрессия",
        })
        return result

    slope, intercept, r2 = linear_regression(hr_values, pace_values)
    if slope is None or r2 < 0.3:
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        result.update({
            "easy": median_pace, "tempo": median_pace - 20, "interval": median_pace - 35,
            "long": median_pace + 15, "hill": median_pace - 30, "recovery": median_pace + 30,
            "method": "медианная регрессия", "r2": r2,
        })
        return result

    def pace_at_hr(hr):
        return int(round(slope * hr + intercept))

    hr_zones = result["hr_zones"]
    result.update({
        "easy": pace_at_hr((hr_zones["easy"][0] + hr_zones["easy"][1]) // 2) if "easy" in hr_zones else 0,
        "tempo": pace_at_hr((hr_zones["tempo"][0] + hr_zones["tempo"][1]) // 2) if "tempo" in hr_zones else 0,
        "interval": pace_at_hr((hr_zones["interval"][0] + hr_zones["interval"][1]) // 2) if "interval" in hr_zones else 0,
        "long": pace_at_hr((hr_zones["long"][0] + hr_zones["long"][1]) // 2) if "long" in hr_zones else 0,
        "hill": pace_at_hr((hr_zones["hill"][0] + hr_zones["hill"][1]) // 2) if "hill" in hr_zones else 0,
        "recovery": pace_at_hr((hr_zones["recovery"][0] + hr_zones["recovery"][1]) // 2) if "recovery" in hr_zones else 0,
        "method": "регрессия (R²=" + f"{r2:.2f}" + ")", "r2": r2,
    })

    if result["tempo"] and result["interval"] and result["tempo"] < result["interval"]:
        result["tempo"] = result["interval"]
    if result["easy"] and result["tempo"] and result["easy"] < result["tempo"]:
        result["easy"] = result["tempo"] + 10
    if result["long"] and result["easy"] and result["long"] < result["easy"]:
        result["long"] = result["easy"] + 10
    if result["recovery"] and result["easy"] and result["recovery"] < result["easy"]:
        result["recovery"] = result["easy"] + 20

    return result


def get_pace_for_type(b, wtype):
    key = WORKOUT_TYPES.get(wtype, {}).get("pace_key")
    if not key or not b.get(key):
        return None
    return b[key]


def get_hr_for_type(b, wtype):
    hr_zones = b.get("hr_zones", {})
    key = WORKOUT_TYPES.get(wtype, {}).get("hr_key")
    if not key or key not in hr_zones:
        return None
    return hr_zones[key]


def baseline_text(b):
    if b["count"] < 3:
        return "мало данных (" + str(b["count"]) + " тренировок)"
    parts = [b["method"]]
    if b.get("easy"):
        parts.append("лёгкий " + sec_to_pace(b["easy"]) + " /км")
    if b.get("tempo"):
        parts.append("темповый " + sec_to_pace(b["tempo"]) + " /км")
    if b.get("interval"):
        parts.append("интервалы " + sec_to_pace(b["interval"]) + " /км")
    if b.get("hill"):
        parts.append("горки " + sec_to_pace(b["hill"]) + " /км")
    if b.get("long"):
        parts.append("длительный " + sec_to_pace(b["long"]) + " /км")
    if b.get("recovery"):
        parts.append("восстановительный " + sec_to_pace(b["recovery"]) + " /км")
    if b.get("hr_max"):
        parts.append("макс. пульс " + str(b["hr_max"]))
    return "; ".join(parts)


# ===================== ГЕНЕРАЦИЯ ПЛАНОВ =====================
def get_median_duration(user, rtype):
    runs = user.get("runs") or []
    durations = [r["dur"] for r in runs if r.get("type") == rtype and r.get("dur")]
    if not durations:
        return None
    return sorted(durations)[len(durations) // 2]


def get_next_quality(user):
    last = user.get("last_quality")
    others = [t for t in QUALITY_TYPES if t != last]
    return random.choice(others) if others else QUALITY_TYPES[0]


def generate_sbu():
    exercises = random.sample(SBU_EXERCISES, min(4, len(SBU_EXERCISES)))
    return "СБУ 10 мин: " + ", ".join(exercises) + ". Каждое 30-40 сек, отдых 20 сек"


def generate_warmup(b):
    pace = sec_to_pace(b["easy"]) if b.get("easy") else "лёгкий"
    return ("📌 Разминка 5 мин: растяжка (ноги, спина, плечи)\n"
            "📌 Лёгкий бег 10 мин: " + pace + " /км\n"
            "📌 " + generate_sbu() + "\n"
            "📌 Ускорения 4×100 м")


def generate_cooldown():
    return "📌 Заминка 10 мин: лёгкий бег + растяжка"


def get_strength_duration(user):
    weeks = user.get("profile", {}).get("strength_weeks", 0)
    if weeks < 2:
        return 40
    elif weeks < 4:
        return 45
    elif weeks < 6:
        return 50
    elif weeks < 8:
        return 55
    return 60


def get_strength_pool(user):
    inventory = user.get("profile", {}).get("inventory", [])
    if "гантели" in inventory:
        key = "dumbbells"
    elif "резинки" in inventory:
        key = "bands"
    else:
        key = "bodyweight"
    return STRENGTH_PROGRAMS.get(key, STRENGTH_PROGRAMS["bodyweight"])


def build_strength_details(user, position):
    pool = get_strength_pool(user)
    week_idx = user.get("profile", {}).get("strength_weeks", 0)
    idx = (week_idx + position * 2) % len(pool)
    program = pool[idx]
    lines = ["💪 " + program["name"] + ""]
    for name, sets, tips in program["exercises"]:
        lines.append("• " + name + " — " + sets)
        lines.append("  📌 " + tips)
    return "\n".join(lines)


def cardio_details(user, hr_str):
    pool = CARDIO_PROGRAMS
    idx = user.get("profile", {}).get("strength_weeks", 0) % len(pool)
    prog = pool[idx]
    out = [prog["name"] + ":"]
    for line in prog["lines"]:
        out.append("📌 " + line)
    return "\n".join(out)


def build_week_plan(user):
    b = get_baselines(user)
    if b["count"] < 3:
        return None

    structure = user.get("week_structure") or DEFAULT_WEEK_STRUCTURE
    quality_type = get_next_quality(user)
    user["last_quality"] = quality_type

    days = []
    strength_slot = 0
    for ws in structure:
        wtype = ws["type"]
        if wtype == "QUALITY":
            wtype = quality_type

        median_dur = get_median_duration(user, wtype)
        if median_dur and wtype != "Силовая":
            dur_min = int(median_dur * random.uniform(0.95, 1.10))
        elif wtype == "Силовая":
            dur_min = get_strength_duration(user)
        elif wtype == "Ходьба":
            dur_min = random.randint(30, 60)
        else:
            dur_min = random.randint(ws["duration"][0], ws["duration"][1])

        hr = get_hr_for_type(b, wtype)
        hr_str = str(hr[0]) + "-" + str(hr[1]) if hr else ""

        pace = get_pace_for_type(b, wtype)
        pace_str = sec_to_pace(pace) if pace else ""

        details = ""
        if wtype in ["Интервалы", "Темповый", "Горки"]:
            details = generate_warmup(b) + "\n"
            if wtype == "Интервалы":
                reps = random.choice([5, 6, 8])
                details += "📌 Основная работа: " + str(reps) + "×500 м быстро, отдых 2 мин трусцой\n"
            elif wtype == "Темповый":
                details += "📌 Основная работа: 20-25 мин в темповом темпе " + pace_str + " /км\n"
            elif wtype == "Горки":
                reps = random.choice([6, 8])
                details += "📌 Основная работа: " + str(reps) + "×подъём в гору 60-90 сек, спуск пешком\n"
            details += generate_cooldown()
        elif wtype in ["Бег легко", "Восстановительный", "Длительный"]:
            details = "Ровно, разговорный темп, можешь говорить фразами."
        elif wtype == "Ходьба":
            details = "Спокойная ходьба на улице или дорожке. Дыши ровно, можешь разговаривать."
        elif wtype == "Силовая":
            details = build_strength_details(user, strength_slot % 2)
            strength_slot += 1
        elif wtype == "Кардио":
            details = cardio_details(user, hr_str)
        else:
            details = "Отдых."

        days.append({
            "day": ws["day"],
            "type": wtype,
            "duration": dur_min,
            "hr": hr_str,
            "pace": pace_str,
            "details": details,
        })

    return {"week": week_key(), "days": days,
            "focus": "Неделя с " + QUALITY_INSTRUMENTAL.get(quality_type, quality_type.lower()) + " в среду"}


def commit_week_plan(user, plan):
    user["plan_week"] = plan
    user["profile"]["strength_weeks"] = user.get("profile", {}).get("strength_weeks", 0) + 1
    save_state()


def render_week(plan):
    if not plan or not plan.get("days"):
        return "📅 План на неделю ещё не готов. Напиши /newweek"
    txt = "📅 НЕДЕЛЯ " + str(plan.get("week", "")) + "\n🎯 " + str(plan.get("focus", "")) + "\n\n"
    for d in plan["days"]:
        emoji = WORKOUT_TYPES.get(d["type"], {}).get("emoji", "🏃")
        txt += emoji + " " + d["day"] + " — " + d["type"]
        if d["type"] != "Отдых":
            txt += " · " + dur_text(d["duration"])
            if d.get("hr"):
                txt += " · ❤️ " + d["hr"] + " уд/мин"
            if d.get("pace"):
                txt += " · ⚡ " + d["pace"] + " /км"
        txt += "\n"
        if d.get("details"):
            for line in d["details"].split("\n"):
                txt += "   " + line + "\n"
        txt += "\n"
    return txt


def generate_week(user, chat_id):
    plan = build_week_plan(user)
    if plan is None:
        send_telegram("⚠️ Нужно минимум 3 тренировки для расчёта темпов. Потренируйся ещё или сделай /import_history.", chat_id)
        return {}
    commit_week_plan(user, plan)
    send_telegram(render_week(plan), chat_id)
    return plan


# ===================== ПАРСИНГ СТРУКТУРЫ НЕДЕЛИ =====================
def parse_structure(text):
    text_lower = text.lower()
    structure = []
    found_days = set()

    for day_name, day_full in DAY_FULL.items():
        pattern = r"(?:" + day_name + "|" + day_full + r"|в\s+" + day_full + r")\s*[:\-]?\s*(\w[\w\s]+?)(?=(?:ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС|понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)|$)"
        match = re.search(pattern, text_lower)
        if match:
            workout_text = match.group(1).strip()
            workout_type = None
            for wtype, synonyms in SYNONYMS.items():
                if any(s in workout_text for s in synonyms):
                    workout_type = wtype
                    break
            if workout_type:
                structure.append({"day": day_name, "type": workout_type})
                found_days.add(day_name)

    if len(found_days) < 7:
        for day_name in DAY_NAMES:
            if day_name not in found_days:
                default = next((ws for ws in DEFAULT_WEEK_STRUCTURE if ws["day"] == day_name), None)
                structure.append({"day": day_name, "type": default["type"] if default else "Отдых"})

    structure.sort(key=lambda x: DAY_NAMES.index(x["day"]))
    return structure


def validate_structure(structure, user):
    warnings = []
    types = [d["type"] for d in structure]

    if sum(1 for t in types if t in QUALITY_TYPES) == 0:
        warnings.append("⚠️ Нет качественной работы (интервалы/темповая/горки). Для прогресса нужна хотя бы одна.")

    for i in range(len(types) - 1):
        if types[i] in QUALITY_TYPES and types[i + 1] in QUALITY_TYPES:
            warnings.append("⚠️ Две качественные работы подряд (" + DAY_NAMES[i] + " и " + DAY_NAMES[i + 1] + "). Это перегруз.")
        if types[i] in QUALITY_TYPES and types[i + 1] == "Силовая":
            warnings.append("⚠️ Силовая после качественной (" + DAY_NAMES[i + 1] + " после " + DAY_NAMES[i] + "). Ноги не восстановятся.")

    long_idx = next((i for i, d in enumerate(structure) if d["type"] == "Длительный"), None)
    if long_idx is not None and long_idx not in [5, 6]:
        warnings.append("⚠️ Длительная не в выходные. Лучше поставить в субботу или воскресенье.")

    level = user.get("profile", {}).get("level", "начинающий")
    if level == "начинающий" and sum(1 for t in types if t != "Отдых") > 5:
        warnings.append("⚠️ 6+ тренировок для начинающего — это много. Рекомендую 4-5.")

    return warnings


# ===================== GARMIN =====================
def get_garmin_credentials(user):
    creds = user.get("garmin_credentials")
    if creds and creds.get("email") and creds.get("password"):
        return creds["email"], creds["password"]
    if GARMIN_EMAIL and GARMIN_PASSWORD:
        return GARMIN_EMAIL, GARMIN_PASSWORD
    return None, None


def restore_tokens(user):
    os.makedirs(TOKEN_DIR, exist_ok=True)
    for name, data in (user.get("garmin_tokens") or {}).items():
        try:
            with open(os.path.join(TOKEN_DIR, name), "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception as e:
            print("Токен", name, ":", e)


def backup_tokens(user):
    tokens = {}
    for path in glob.glob(os.path.join(TOKEN_DIR, "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                tokens[os.path.basename(path)] = json.load(f)
        except Exception:
            pass
    if tokens and tokens != user.get("garmin_tokens"):
        user["garmin_tokens"] = tokens
        save_state()


def garmin_login(user):
    email, password = get_garmin_credentials(user)
    if not email or not password:
        raise Exception("Garmin не настроен. Пройди онбординг через /reset")
    restore_tokens(user)
    client = garminconnect.Garmin(email, password)
    try:
        client.login(TOKEN_DIR)
    except TypeError:
        client.login()
    except Exception as e:
        print("Вход по токенам не удался:", e)
        client.login()
    backup_tokens(user)
    return client


def get_category(act_type):
    t = str(act_type).lower()
    if "running" in t:
        return "Бег"
    if "strength" in t or "indoor_cardio" in t:
        return "Силовая"
    if "swimming" in t:
        return "Плавание"
    if "cycling" in t or "elliptical" in t:
        return "Кардио"
    if "walking" in t or "hiking" in t:
        return "Ходьба"
    return "Кардио"


def get_recovery(user, client, date_str):
    rec = {}
    try:
        sl = client.get_sleep_data(date_str) or {}
        sec = (sl.get("dailySleepDTO") or {}).get("sleepTimeSeconds") or 0
        if sec:
            rec["sleep_h"] = round(sec / 3600.0, 1)
    except Exception as e:
        print("Сон:", e)
    try:
        h = client.get_hrv_data(date_str) or {}
        s = h.get("hrvSummary") or {}
        if s.get("lastNightAvg"):
            rec["hrv"] = int(s["lastNightAvg"])
        if s.get("weeklyAvg"):
            rec["hrv_base"] = int(s["weeklyAvg"])
    except Exception as e:
        print("HRV:", e)
    try:
        st = client.get_stats(date_str) or {}
        if st.get("restingHeartRate"):
            rec["rhr"] = int(st["restingHeartRate"])
    except Exception as e:
        print("Пульс покоя:", e)
    hist = [x for x in (user.get("rhr_hist") or []) if x.get("date") != date_str]
    if rec.get("rhr"):
        hist.append({"date": date_str, "v": rec["rhr"]})
    hist = hist[-14:]
    user["rhr_hist"] = hist
    prev = [x["v"] for x in hist[:-1]][-7:]
    if prev and rec.get("rhr"):
        rec["rhr_base"] = int(round(sum(prev) / len(prev)))
    rec["date"] = date_str
    user["recovery"] = rec
    return rec


def process_activity(user, chat_id, activity, client):
    cat = get_category((activity.get("activityType") or {}).get("typeKey", ""))
    date_str = str(activity.get("startTimeLocal", "")).replace("T", " ")[:16]
    dist_km = round((activity.get("distance") or 0) / 1000.0, 2)
    dur_min = round((activity.get("duration") or 0) / 60.0, 1)
    hr = activity.get("averageHR") or "н/д"
    hrmax = activity.get("maxHR") or "н/д"
    calories = activity.get("calories") or 0
    
    # Каденс и мощность
    cadence = activity.get("averageRunningCadenceInStepsPerMinute") or activity.get("averageCadence")
    power = activity.get("averagePower")
    max_power = activity.get("maxPower")

    metrics = "🏃 " + cat.upper() + " · " + date_str + "\n\n"
    
    if cat in ["Бег", "Ходьба", "Плавание"] and dist_km > 0.1:
        metrics += "📏 Дистанция: " + str(dist_km) + " км\n"
        if cat in ["Бег", "Ходьба"]:
            pace = mmss((dur_min * 60) / dist_km)
            metrics += "⚡ Темп: " + pace + " /км\n"
            if cadence:
                metrics += "👣 Каденс: " + str(int(cadence)) + " ш/мин\n"
                
    metrics += "⏱ Время: " + dur_text(dur_min) + "\n"
    metrics += "❤️ Пульс: средний " + str(hr) + " / макс " + str(hrmax) + "\n"
    if power:
        metrics += "⚡ Мощность: " + str(int(power)) + " Вт"
        if max_power:
            metrics += " (макс " + str(int(max_power)) + ")"
        metrics += "\n"
    metrics += "🔥 Калории: " + str(calories) + "\n"

    rec = get_recovery(user, client, today())
    if rec.get("sleep_h"):
        metrics += "\n😴 Сон: " + str(rec["sleep_h"]) + " ч\n"
    if rec.get("hrv"):
        metrics += "📉 HRV: " + str(rec["hrv"]) + " мс"
        if rec.get("hrv_base"):
            metrics += " (норма " + str(rec["hrv_base"]) + ")"
        metrics += "\n"

    send_telegram(metrics, chat_id)

    plan = user.get("plan_week") or {}
    days = plan.get("days") or []
    today_plan = ""
    if len(days) == 7:
        today_idx = now().weekday()
        tp = days[today_idx]
        today_plan = tp.get("type", "") + " " + str(tp.get("duration", "")) + " мин"
        if tp.get("hr"):
            today_plan += ", пульс " + tp["hr"]

    goal = user.get("profile", {}).get("goal") or "не задана"
    
    prompt = ("План на сегодня: " + (today_plan or "не задан") + "\n"
              "Глобальная цель (только для контекста, НЕ сравнивай с ней): " + goal + "\n"
              "Тип тренировки: " + cat + "\n"
              "Тренировка:\n" + metrics + "\n\n"
              "Дай разбор именно для типа '" + cat + "'. "
              "НЕ сравнивай с глобальной целью — она долгосрочная. "
              "Оцени пульс, длительность, каденс (если есть) и соответствие плану на день. "
              "Дай короткую рекомендацию.")
              
    analysis = ask_gigachat(prompt)
    send_telegram(analysis, chat_id)

    if cat in ("Бег", "Ходьба") and isinstance(hr, (int, float)) and dur_min > 5:
        runs = user.get("runs") or []
        entry = {"date": date_str, "dist": dist_km, "dur": dur_min, "hr": hr,
                 "hrmax": hrmax if isinstance(hrmax, (int, float)) else 0,
                 "type": cat, "calories": calories,
                 "cadence": int(cadence) if cadence else None,
                 "power": int(power) if power else None}
        if dist_km > 0.05:
            entry["pace_sec"] = int(round(dur_min * 60 / dist_km))
        runs.append(entry)
        user["runs"] = runs[-30:]
    save_state()

def check_garmin(user, chat_id, manual=False):
    try:
        client = garmin_login(user)
        acts = client.get_activities(0, 5) or []
        processed = list(user.get("processed") or [])
        new_count = 0
        for act in reversed(acts):
            aid = str(act.get("activityId"))
            if aid in processed:
                continue
            process_activity(user, chat_id, act, client)
            processed.append(aid)
            new_count += 1
            time.sleep(2)
        user["processed"] = processed[-300:]
        user["last_check"] = now().strftime("%Y-%m-%d %H:%M")
        save_state()
        if manual:
            send_telegram("✅ Проверка выполнена. Новых: " + str(new_count), chat_id)
    except Exception as e:
        print("Garmin:", e)
        if manual:
            send_telegram("⚠️ Ошибка: " + str(e)[:300], chat_id)


def import_history(user, chat_id, count=30):
    try:
        client = garmin_login(user)
        acts = client.get_activities(0, count) or []
        processed = set(user.get("processed") or [])
        runs = user.get("runs") or []
        imported = 0

        for act in reversed(acts):
            aid = str(act.get("activityId"))
            if aid in processed:
                continue

            cat = get_category((act.get("activityType") or {}).get("typeKey", ""))
            date_str = str(act.get("startTimeLocal", "")).replace("T", " ")[:16]
            dist_km = round((act.get("distance") or 0) / 1000.0, 2)
            dur_min = round((act.get("duration") or 0) / 60.0, 1)
            hr = act.get("averageHR")
            hrmax = act.get("maxHR")
            calories = act.get("calories") or 0

            if cat in ("Бег", "Ходьба") and isinstance(hr, (int, float)) and dur_min > 5 and dist_km > 0.3:
                pace_sec = int(round(dur_min * 60 / dist_km)) if dist_km > 0.05 else 0
                runs.append({
                    "date": date_str, "dist": dist_km, "dur": dur_min,
                    "hr": hr, "hrmax": hrmax if isinstance(hrmax, (int, float)) else 0,
                    "type": cat, "pace_sec": pace_sec, "calories": calories,
                })

            processed.add(aid)
            imported += 1
            time.sleep(1.5)

        user["processed"] = list(processed)[-500:]
        user["runs"] = runs[-30:]
        save_state()

        b = get_baselines(user)
        msg = ("✅ Импорт завершён\n\n"
               "📥 Обработано: " + str(imported) + " тренировок\n"
               "🏃 Беговых: " + str(len([r for r in runs if r.get("type") == "Бег"])) + "\n\n"
               "📊 " + b["method"] + "\n")
        if b.get("easy"):
            msg += "⚡ Лёгкий: " + sec_to_pace(b["easy"]) + " /км\n"
        if b.get("tempo"):
            msg += "⚡ Темповый: " + sec_to_pace(b["tempo"]) + " /км\n"
        if b.get("interval"):
            msg += "⚡ Интервалы: " + sec_to_pace(b["interval"]) + " /км\n"
        send_telegram(msg, chat_id)
    except Exception as e:
        send_telegram("⚠️ Ошибка импорта: " + str(e)[:300], chat_id)


# ===================== РЕЖИМ СОРЕВНОВАНИЙ =====================
def set_race_mode(user, chat_id, date_str, distance):
    race_date = None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            race_date = datetime.strptime(date_str, fmt).replace(tzinfo=TZ)
            break
        except Exception:
            continue
    if not race_date:
        send_telegram("❌ Формат даты: ДД.ММ.ГГГГ или ГГГГ-ММ-ДД", chat_id)
        return

    user["race_mode"] = {"date": race_date.strftime("%Y-%m-%d"), "distance": distance}
    user["race_date"] = race_date.strftime("%Y-%m-%d")
    save_state()
    send_telegram("🏁 Режим соревнований активирован!\n\n"
                  "📅 Дата: " + race_date.strftime("%d.%m.%Y") + "\n"
                  "🎯 Дистанция: " + distance + "\n\n"
                  "За 10 дней до старта включится подводка.\n"
                  "После гонки — неделя восстановления.", chat_id)


def check_race_mode(user):
    if not user.get("race_date"):
        return None
    race_date = datetime.strptime(user["race_date"], "%Y-%m-%d").replace(tzinfo=TZ)
    days_until = (race_date - now()).days
    if 0 <= days_until <= 10:
        return "taper"
    elif -7 <= days_until < 0:
        return "recovery"
    return None


def fill_plan_hr(user, plan):
    b = get_baselines(user)
    for d in plan["days"]:
        hr = get_hr_for_type(b, d["type"])
        if hr and not d.get("hr"):
            d["hr"] = str(hr[0]) + "-" + str(hr[1])
        pace = get_pace_for_type(b, d["type"])
        if pace and not d.get("pace"):
            d["pace"] = sec_to_pace(pace)
    return plan


def build_taper_week(user):
    dist = (user.get("race_mode") or {}).get("distance", "")
    days = [
        {"day": "ПН", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых."},
        {"day": "ВТ", "type": "Восстановительный", "duration": 30, "hr": "", "pace": "", "details": "Очень легко + СБУ 5 мин."},
        {"day": "СР", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых."},
        {"day": "ЧТ", "type": "Бег легко", "duration": 25, "hr": "", "pace": "", "details": "20 мин легко + 3×100 м ускорения."},
        {"day": "ПТ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых."},
        {"day": "СБ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых. Можно прогулка."},
        {"day": "ВС", "type": "Длительный", "duration": 0, "hr": "", "pace": "", "details": "🏁 ГОНКА " + dist + "!"},
    ]
    return fill_plan_hr(user, {"week": week_key(), "days": days, "focus": "Подводка к соревнованиям"})


def build_recovery_week(user):
    days = [
        {"day": "ПН", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых."},
        {"day": "ВТ", "type": "Восстановительный", "duration": 30, "hr": "", "pace": "", "details": "Очень легко."},
        {"day": "СР", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых или прогулка."},
        {"day": "ЧТ", "type": "Бег легко", "duration": 35, "hr": "", "pace": "", "details": "Лёгкий бег."},
        {"day": "ПТ", "type": "Силовая", "duration": 30, "hr": "", "pace": "", "details": "Лёгкая силовая верх+кор."},
        {"day": "СБ", "type": "Кардио", "duration": 30, "hr": "", "pace": "", "details": "Лёгкое кардио."},
        {"day": "ВС", "type": "Бег легко", "duration": 50, "hr": "", "pace": "", "details": "Лёгкий бег."},
    ]
    return fill_plan_hr(user, {"week": week_key(), "days": days, "focus": "Восстановление после гонки"})


# ===================== ВОДА =====================
def get_water(user):
    w = user.get("water") or {}
    if w.get("date") != today():
        if w.get("date"):
            hist = user.get("water_history") or []
            hist.append({"date": w["date"], "amount": w.get("amount", 0),
                         "target": w.get("target", BASE_WATER)})
            user["water_history"] = hist[-60:]
        w = {"date": today(), "amount": 0, "target": BASE_WATER}
        user["water"] = w
        save_state()
    return w


def add_water(user, ml):
    w = get_water(user)
    w["amount"] = int(w.get("amount", 0)) + int(ml)
    user["water"] = w
    save_state()
    return w


def water_markup():
    return {"inline_keyboard": [
        [{"text": "💧 200 мл", "callback_data": "water_200"},
         {"text": "💧 400 мл", "callback_data": "water_400"}],
        [{"text": "💧 500 мл", "callback_data": "water_500"},
         {"text": "🚰 Свой объём", "callback_data": "water_custom"}]]}


# ===================== ОТЧЁТЫ =====================
def get_daily_stats(user):
    runs = user.get("runs") or []
    week_ago = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
    daily = {i: {"km": 0, "cal": 0} for i in range(7)}
    for r in runs:
        d_str = r.get("date", "")[:10]
        if d_str >= week_ago:
            try:
                dt = datetime.strptime(d_str, "%Y-%m-%d")
                idx = dt.weekday()
                daily[idx]["km"] += r.get("dist", 0)
                daily[idx]["cal"] += r.get("calories", 0)
            except Exception:
                pass
    return [daily[i] for i in range(7)]


def get_pace_trend(user):
    runs = user.get("runs") or []
    return [r for r in runs if r.get("type") == "Бег" and r.get("pace_sec")][-10:]


def get_weekly_stats(user):
    runs = user.get("runs") or []
    week_ago = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
    week_runs = [r for r in runs if r.get("date", "")[:10] >= week_ago]
    if not week_runs:
        return None

    running_runs = [r for r in week_runs if r.get("type") == "Бег"]
    walk_runs = [r for r in week_runs if r.get("type") == "Ходьба"]
    avg_pace = 0
    if running_runs:
        paces = [r["pace_sec"] for r in running_runs if r.get("pace_sec")]
        if paces:
            avg_pace = sum(paces) // len(paces)

    hrs = [r["hr"] for r in week_runs if isinstance(r.get("hr"), (int, float))]
    avg_hr = int(sum(hrs) / len(hrs)) if hrs else 0

    wh = user.get("water_history") or []
    week_water = [x for x in wh if x.get("date", "") >= week_ago]
    water_drunk = sum(x.get("amount", 0) for x in week_water)
    water_target = sum(x.get("target", 0) for x in week_water)

    return {
        "week": week_key(),
        "total_km": round(sum(r.get("dist", 0) for r in week_runs), 1),
        "walk_km": round(sum(r.get("dist", 0) for r in walk_runs), 1),
        "total_time": sum(r.get("dur", 0) for r in week_runs),
        "total_calories": int(sum(r.get("calories", 0) for r in week_runs)),
        "avg_pace": avg_pace,
        "avg_hr": avg_hr,
        "run_count": len(running_runs),
        "total_count": len(week_runs),
        "water_drunk": water_drunk,
        "water_target": water_target,
    }


def get_calorie_comparisons(calories):
    comparisons = []
    for forms, kcal, emoji in CALORIE_COMPARISONS:
        count = int(calories // kcal)
        if 1 <= count <= 30:
            comparisons.append((forms, count, emoji))
    if len(comparisons) <= 2:
        return comparisons
    return random.sample(comparisons, 2)


def get_font(size):
    try:
        from PIL import ImageFont
        font_path = os.path.join(BASE_DIR, "DejaVuSans.ttf")
        if os.path.exists(font_path):
            return ImageFont.truetype(font_path, size)
        return ImageFont.load_default()
    except Exception:
        return None


def create_weekly_report_image(user, stats, comparisons, prev=None):
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    width, height = 1080, 2600
    img = Image.new("RGB", (width, height), color=(26, 31, 46))
    draw = ImageDraw.Draw(img)

    font_title = get_font(52)
    font_text = get_font(38)
    font_small = get_font(30)

    y = 60
    draw.text((60, y), "ОТЧЁТ ЗА НЕДЕЛЮ " + str(stats["week"]), fill="white", font=font_title)
    y += 90

    lines = [
        "Тренировок: " + str(stats["total_count"]) + " (беговых: " + str(stats["run_count"]) + ")",
        "Километраж: " + str(stats["total_km"]) + " км",
        "Время: " + dur_text(stats["total_time"]),
    ]
    if stats.get("walk_km"):
        lines.append("Ходьба: " + str(stats["walk_km"]) + " км")
    if stats["avg_pace"]:
        lines.append("Средний темп: " + sec_to_pace(stats["avg_pace"]) + " /км")
    if stats["avg_hr"]:
        lines.append("Средний пульс: " + str(stats["avg_hr"]) + " уд/мин")
    lines.append("Сожжено: " + str(stats["total_calories"]) + " ккал")

    for line in lines:
        draw.text((60, y), line, fill="white", font=font_text)
        y += 56

    y += 20
    drunk = stats.get("water_drunk", 0)
    target = stats.get("water_target", 0)
    if target > 0:
        diff = target - drunk
        if diff > 0:
            water_line = "Вода: " + str(drunk) + " мл из " + str(target) + " мл (не дотянул " + str(diff) + " мл)"
        else:
            water_line = "Вода: " + str(drunk) + " мл из " + str(target) + " мл (норма выполнена!)"
        draw.text((60, y), water_line, fill=(122, 199, 255), font=font_text)
        y += 56

    y += 10
    if prev:
        km_diff = stats["total_km"] - prev.get("total_km", 0)
        sign = "+" if km_diff >= 0 else ""
        draw.text((60, y), "К прошлой неделе: " + sign + f"{km_diff:.1f}" + " км",
                  fill=(154, 222, 128), font=font_small)
    else:
        draw.text((60, y), "Это твоя первая неделя — добро пожаловать!",
                  fill=(251, 146, 60), font=font_small)
    y += 46

    if comparisons:
        y += 10
        comp = comparison_text(comparisons, with_emoji=False)
        draw.text((60, y), "Это как " + comp, fill=(251, 146, 60), font=font_small)

    font_path = os.path.join(BASE_DIR, "DejaVuSans.ttf")
    if not os.path.exists(font_path):
        font_path = None
    font_prop = FontProperties(fname=font_path) if font_path else None

    try:
        fig, axes = plt.subplots(3, 1, figsize=(10.8, 14), facecolor='#1a1f2e')
        fig.subplots_adjust(hspace=0.4)

        pace_runs = get_pace_trend(user)
        if pace_runs:
            dates = [r.get("date", "")[5:10] for r in pace_runs]
            paces_min = [r["pace_sec"] / 60.0 for r in pace_runs]
            axes[0].plot(dates, paces_min, color='#fb923c', marker='o', linewidth=2, markersize=6)
            axes[0].set_title("Темп последних тренировок (мин/км)", color='white', fontproperties=font_prop, fontsize=14)
            axes[0].set_ylabel("мин/км", color='white', fontproperties=font_prop)
            axes[0].tick_params(colors='white')
            axes[0].spines['bottom'].set_color('white')
            axes[0].spines['left'].set_color('white')
            axes[0].spines['top'].set_visible(False)
            axes[0].spines['right'].set_visible(False)
            axes[0].set_facecolor('#1a1f2e')
            axes[0].invert_yaxis()
        else:
            axes[0].text(0.5, 0.5, "Нет данных по темпу", color='gray', ha='center', fontproperties=font_prop)
            axes[0].set_facecolor('#1a1f2e')

        daily = get_daily_stats(user)
        days_labels = DAY_NAMES
        km_vals = [d["km"] for d in daily]
        axes[1].bar(days_labels, km_vals, color='#9a3412', width=0.6)
        axes[1].set_title("Километраж по дням", color='white', fontproperties=font_prop, fontsize=14)
        axes[1].set_ylabel("км", color='white', fontproperties=font_prop)
        axes[1].tick_params(colors='white')
        axes[1].spines['bottom'].set_color('white')
        axes[1].spines['left'].set_color('white')
        axes[1].spines['top'].set_visible(False)
        axes[1].spines['right'].set_visible(False)
        axes[1].set_facecolor('#1a1f2e')

        cal_vals = [d["cal"] for d in daily]
        axes[2].bar(days_labels, cal_vals, color='#1e40af', width=0.6)
        axes[2].set_title("Сожжено калорий по дням", color='white', fontproperties=font_prop, fontsize=14)
        axes[2].set_ylabel("ккал", color='white', fontproperties=font_prop)
        axes[2].tick_params(colors='white')
        axes[2].spines['bottom'].set_color('white')
        axes[2].spines['left'].set_color('white')
        axes[2].spines['top'].set_visible(False)
        axes[2].spines['right'].set_visible(False)
        axes[2].set_facecolor('#1a1f2e')

        chart_path = os.path.join(tempfile.gettempdir(), "charts_temp.png")
        fig.savefig(chart_path, facecolor=fig.get_facecolor(), bbox_inches='tight', dpi=100)
        plt.close(fig)

        chart_img = Image.open(chart_path).convert("RGB")
        chart_img = chart_img.resize((width, int(chart_img.height * width / chart_img.width)), Image.LANCZOS)
        img.paste(chart_img, (0, y))
        try:
            os.remove(chart_path)
        except Exception:
            pass
    except Exception as e:
        print("Ошибка генерации графиков:", e)
        draw.text((60, y), "(Графики не удалось построить)", fill="red", font=font_small)

    img_path = os.path.join(tempfile.gettempdir(), "weekly_report_" + str(stats["week"]) + ".png")
    img.save(img_path)
    return img_path


def weekly_report_text(stats, comparisons, prev=None):
    report = "📊 ОТЧЁТ ЗА НЕДЕЛЮ " + str(stats["week"]) + "\n\n"
    report += "✅ Тренировок: " + str(stats["total_count"]) + " (беговых: " + str(stats["run_count"]) + ")\n"
    report += "📏 Километраж: " + str(stats["total_km"]) + " км\n"
    if stats.get("walk_km"):
        report += "🚶 Ходьба: " + str(stats["walk_km"]) + " км\n"
    report += "⏱ Время: " + dur_text(stats["total_time"]) + "\n"
    if stats["avg_pace"]:
        report += "⚡ Средний темп: " + sec_to_pace(stats["avg_pace"]) + " /км\n"
    if stats["avg_hr"]:
        report += "❤️ Средний пульс: " + str(stats["avg_hr"]) + " уд/мин\n"
    report += "🔥 Сожжено: " + str(stats["total_calories"]) + " ккал\n"

    target = stats.get("water_target", 0)
    if target > 0:
        drunk = stats.get("water_drunk", 0)
        diff = target - drunk
        if diff > 0:
            report += "💧 Вода: " + str(drunk) + " мл из " + str(target) + " мл (не дотянул " + str(diff) + " мл)\n"
        else:
            report += "💧 Вода: " + str(drunk) + " мл из " + str(target) + " мл (норма выполнена!)\n"

    if prev:
        km_diff = stats["total_km"] - prev.get("total_km", 0)
        sign = "+" if km_diff >= 0 else ""
        report += "\n📈 К прошлой неделе: " + sign + f"{km_diff:.1f}" + " км\n"
    else:
        report += "\n🎉 Это твоя первая неделя — добро пожаловать!\n"

    if comparisons:
        comp = comparison_text(comparisons)
        report += "\n🔥 Это как " + comp + "\n"
    return report


def generate_weekly_report(user, chat_id):
    stats = get_weekly_stats(user)
    if not stats or stats["run_count"] < 2:
        return

    user["weekly_report_sent"] = week_key()

    history = user.get("weekly_history") or []
    prev = history[-1] if history else None
    history.append(stats)
    user["weekly_history"] = history[-52:]

    comparisons = get_calorie_comparisons(stats["total_calories"])
    img_path = create_weekly_report_image(user, stats, comparisons, prev)

    if img_path and send_photo(chat_id, img_path, caption="📊 Отчёт за неделю " + str(stats["week"])):
        try:
            os.remove(img_path)
        except Exception:
            pass
    else:
        send_telegram(weekly_report_text(stats, comparisons, prev), chat_id)

    save_state()


def generate_monthly_report(user, chat_id):
    runs = user.get("runs") or []
    month_start = (now() - timedelta(days=30)).strftime("%Y-%m-%d")
    month_runs = [r for r in runs if r.get("date", "")[:10] >= month_start]
    if not month_runs:
        return

    user["monthly_report_sent"] = now().strftime("%Y-%m")

    total_km = round(sum(r.get("dist", 0) for r in month_runs), 1)
    walk_km = round(sum(r.get("dist", 0) for r in month_runs if r.get("type") == "Ходьба"), 1)
    total_time = sum(r.get("dur", 0) for r in month_runs)
    total_cal = int(sum(r.get("calories", 0) for r in month_runs))

    running = [r for r in month_runs if r.get("type") == "Бег"]
    avg_pace = 0
    if running:
        paces = [r["pace_sec"] for r in running if r.get("pace_sec")]
        if paces:
            avg_pace = sum(paces) // len(paces)

    wh = user.get("water_history") or []
    month_water = [x for x in wh if x.get("date", "") >= month_start]
    w_drunk = sum(x.get("amount", 0) for x in month_water)
    w_target = sum(x.get("target", 0) for x in month_water)

    mh = user.get("monthly_history") or []
    prev = mh[-1] if mh else None
    mh.append({"month": now().strftime("%Y-%m"), "km": total_km, "time": total_time,
               "calories": total_cal, "avg_pace": avg_pace, "count": len(month_runs)})
    user["monthly_history"] = mh[-12:]

    report = "📊 МЕСЯЧНЫЙ ОТЧЁТ " + now().strftime("%B %Y") + "\n\n"
    report += "🏃 Тренировок: " + str(len(month_runs)) + "\n"
    report += "📏 Километраж: " + str(total_km) + " км\n"
    if walk_km:
        report += "🚶 Ходьба: " + str(walk_km) + " км\n"
    report += "⏱ Время: " + dur_text(total_time) + "\n"
    report += "🔥 Калории: " + str(total_cal) + " ккал\n"
    if avg_pace:
        report += "⚡ Средний темп: " + sec_to_pace(avg_pace) + " /км\n"
    if w_target > 0:
        diff = w_target - w_drunk
        if diff > 0:
            report += "💧 Вода: " + str(w_drunk) + " мл из " + str(w_target) + " мл (не дотянул " + str(diff) + " мл)\n"
        else:
            report += "💧 Вода: " + str(w_drunk) + " мл из " + str(w_target) + " мл (норма выполнена!)\n"

    if prev:
        km_diff = total_km - prev.get("km", 0)
        sign = "+" if km_diff >= 0 else ""
        report += "\n📈 К прошлому месяцу: " + sign + f"{km_diff:.1f}" + " км\n"
    else:
        report += "\n🎉 Это твой первый месяц с ботом — отличная база для старта!\n"

    comparisons = get_calorie_comparisons(total_cal)
    if comparisons:
        comp = comparison_text(comparisons)
        report += "\n🔥 Это как " + comp + "\n"

    if running:
        longest = max(running, key=lambda r: r.get("dist", 0))
        fastest = min([r for r in running if r.get("pace_sec")], key=lambda r: r["pace_sec"], default=None)
        report += "\n🏆 ДОСТИЖЕНИЯ МЕСЯЦА\n"
        report += "• Самая длинная: " + str(longest.get("dist", 0)) + " км (" + str(longest.get("date", ""))[:10] + ")\n"
        if fastest:
            report += "• Самая быстрая: " + sec_to_pace(fastest["pace_sec"]) + " /км (" + str(fastest.get("date", ""))[:10] + ")\n"

    goal = user.get("profile", {}).get("goal")
    if goal and avg_pace:
        report += "\n🎯 Цель: " + goal + "\nСредний темп месяца: " + sec_to_pace(avg_pace) + " /км — держим курс!\n"

    send_telegram(report, chat_id)

    try:
        from PIL import Image, ImageDraw
        width, height = 1080, 1400
        img1 = Image.new("RGB", (width, height), color=(26, 31, 46))
        draw1 = ImageDraw.Draw(img1)

        font_title = get_font(52)
        font_text = get_font(38)
        font_small = get_font(30)

        y = 60
        draw1.text((60, y), "МЕСЯЧНЫЙ ОТЧЁТ", fill="white", font=font_title)
        y += 30
        draw1.text((60, y), now().strftime("%B %Y"), fill=(156, 163, 175), font=font_small)
        y += 80

        lines = [
            ("🏃 Тренировок", str(len(month_runs))),
            ("📏 Километраж", str(total_km) + " км"),
        ]
        if walk_km:
            lines.append(("🚶 Ходьба", str(walk_km) + " км"))
        lines.extend([
            ("⏱ Время", dur_text(total_time)),
            ("🔥 Калории", str(total_cal) + " ккал"),
        ])
        if avg_pace:
            lines.append(("⚡ Средний темп", sec_to_pace(avg_pace) + " /км"))

        for label, value in lines:
            draw1.text((60, y), label, fill=(156, 163, 175), font=font_small)
            draw1.text((60, y + 32), value, fill="white", font=font_text)
            y += 90

        if w_target > 0:
            draw1.text((60, y), "💧 Вода", fill=(156, 163, 175), font=font_small)
            diff = w_target - w_drunk
            if diff > 0:
                water_val = str(w_drunk) + " мл из " + str(w_target) + " мл (не дотянул " + str(diff) + " мл)"
            else:
                water_val = str(w_drunk) + " мл из " + str(w_target) + " мл ✓"
            draw1.text((60, y + 32), water_val, fill=(122, 199, 255), font=font_text)
            y += 90

        if prev:
            km_diff = total_km - prev.get("km", 0)
            sign = "+" if km_diff >= 0 else ""
            color = (154, 222, 128) if km_diff >= 0 else (248, 113, 113)
            draw1.text((60, y), "📈 К прошлому месяцу", fill=(156, 163, 175), font=font_small)
            draw1.text((60, y + 32), sign + f"{km_diff:.1f}" + " км", fill=color, font=font_text)

        img1_path = os.path.join(tempfile.gettempdir(), "monthly_report_1_" + now().strftime("%Y-%m") + ".png")
        img1.save(img1_path)
        send_photo(chat_id, img1_path, caption="📊 Месячный отчёт — часть 1")
        try:
            os.remove(img1_path)
        except Exception:
            pass
    except Exception as e:
        print("Ошибка картинки 1:", e)

    try:
        font_path = os.path.join(BASE_DIR, "DejaVuSans.ttf")
        if not os.path.exists(font_path):
            font_path = None
        font_prop = FontProperties(fname=font_path) if font_path else None

        fig, ax = plt.subplots(figsize=(10.8, 8), facecolor='#1a1f2e')

        if len(mh) >= 2:
            months = [m["month"] for m in mh]
            km_vals = [m["km"] for m in mh]
            ax.plot(months, km_vals, color='#fb923c', marker='o', linewidth=2, markersize=8, label='Километраж')
            ax.set_title("Прогресс по месяцам", color='white', fontproperties=font_prop, fontsize=16)
            ax.set_ylabel("км", color='white', fontproperties=font_prop, fontsize=12)
            ax.tick_params(colors='white')
            ax.spines['bottom'].set_color('white')
            ax.spines['left'].set_color('white')
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)
            ax.set_facecolor('#1a1f2e')
            ax.legend(prop=font_prop, facecolor='#1a1f2e', edgecolor='white', labelcolor='white')
        else:
            ax.text(0.5, 0.5, "Нужно минимум 2 месяца данных", color='gray', ha='center', fontproperties=font_prop)
            ax.set_facecolor('#1a1f2e')

        chart_path = os.path.join(tempfile.gettempdir(), "monthly_chart.png")
        fig.savefig(chart_path, facecolor=fig.get_facecolor(), bbox_inches='tight', dpi=100)
        plt.close(fig)

        send_photo(chat_id, chart_path, caption="📊 Месячный отчёт — график прогресса")
        try:
            os.remove(chart_path)
        except Exception:
            pass
    except Exception as e:
        print("Ошибка картинки 2:", e)

    save_state()


# ===================== ПЛАНИРОВЩИК =====================
def mark(user, bucket, key, limit=60):
    items = list(user.get(bucket) or [])
    if key in items:
        return False
    items.append(key)
    user[bucket] = items[-limit:]
    save_state()
    return True


def scheduler():
    print("Планировщик запущен, часовой пояс:", TZ_NAME)
    while True:
        try:
            n = now()
            d = n.strftime("%Y-%m-%d")

            for chat_id, user in list(STATE["users"].items()):
                if not user.get("onboarding_done"):
                    continue

                get_water(user)

                if n.hour in WATER_HOURS and n.minute < 2:
                    if mark(user, "water_sent", d + "-" + str(n.hour)):
                        w = get_water(user)
                        left = max(0, int(w["target"]) - int(w["amount"]))
                        send_telegram("💧 ВРЕМЯ ПИТЬ ВОДУ\n\nВыпито: " + str(w["amount"]) + " мл из " +
                                      str(w["target"]) + " мл\nОсталось: " + str(left) + " мл",
                                      chat_id, reply_markup=water_markup())

                if n.hour == EVENING_HOUR and EVENING_MIN <= n.minute < EVENING_MIN + 3:
                    if mark(user, "eve_done", d):
                        send_tomorrow_reminder(user, chat_id)

                if n.hour in GARMIN_CHECK_HOURS and n.minute < 2:
                    if mark(user, "garmin_done", d + "-" + str(n.hour)):
                        check_garmin(user, chat_id)

                if n.weekday() == 0 and n.hour == 7 and 10 <= n.minute < 15:
                    if mark(user, "plan_done", "w-" + week_key()):
                        race = check_race_mode(user)
                        if race == "taper":
                            plan = build_taper_week(user)
                        elif race == "recovery":
                            plan = build_recovery_week(user)
                        else:
                            plan = build_week_plan(user)
                        if plan:
                            commit_week_plan(user, plan)
                            send_telegram("📅 План на неделю готов!\n\n" + render_week(plan), chat_id)

                if n.weekday() == 0 and n.hour == 9 and n.minute < 2:
                    if user.get("weekly_report_sent") != week_key():
                        generate_weekly_report(user, chat_id)

                if n.day == 1 and n.hour == 9 and n.minute < 2:
                    if user.get("monthly_report_sent") != n.strftime("%Y-%m"):
                        generate_monthly_report(user, chat_id)
        except Exception as e:
            print("Планировщик:", e)
        time.sleep(30)


def send_tomorrow_reminder(user, chat_id):
    plan = user.get("plan_week") or {}
    days = plan.get("days") or []
    if len(days) < 7:
        return
    idx = (now().weekday() + 1) % 7
    d = days[idx]
    emoji = WORKOUT_TYPES.get(d["type"], {}).get("emoji", "🏃")
    txt = "🌙 ЗАВТРА (" + DAY_FULL.get(d["day"], d["day"]) + ")\n\n"
    txt += emoji + " " + d["type"]
    if d["type"] != "Отдых":
        txt += " · " + dur_text(d["duration"])
        if d.get("hr"):
            txt += " · ❤️ " + d["hr"]
        if d.get("pace"):
            txt += " · ⚡ " + d["pace"]
    txt += "\n\n"
    if d.get("details"):
        txt += d["details"] + "\n\n"

    if d["type"] == "Отдых":
        markup = {"inline_keyboard": [[{"text": "👍 Понял", "callback_data": "confirm_tomorrow"}]]}
    else:
        markup = {"inline_keyboard": [
            [{"text": "✅ Сделаю", "callback_data": "confirm_tomorrow"},
             {"text": "⏸ Пропустить", "callback_data": "skip_tomorrow"},
             {"text": "🔄 Перенести", "callback_data": "move_tomorrow"}]]}
    send_telegram(txt, chat_id, reply_markup=markup)


# ===================== ОНБОРДИНГ =====================
def start_onboarding(chat_id):
    user = get_user(chat_id)
    user["onboarding_step"] = 1
    user["onboarding_done"] = False
    save_state()
    send_telegram("👋 Привет! Я твой персональный ИИ-тренер.\n\n"
                  "Давай познакомимся. Как к тебе обращаться?", chat_id)


def finish_onboarding(user, chat_id):
    user["onboarding_done"] = True
    for key in ("onboarding_step", "pending_structure"):
        if key in user:
            del user[key]
    save_state()
    send_telegram("✅ Онбординг завершён!\n\n"
                  "Напиши /import_history — я подтяну последние 30 тренировок из Garmin "
                  "и рассчитаю твои рабочие темпы и пульс.\n\n"
                  "Потом напиши /newweek — соберу план на неделю.", chat_id)


def handle_onboarding(chat_id, text):
    user = get_user(chat_id)
    step = user.get("onboarding_step", 1)

    if text.startswith("/"):
        send_telegram("Сейчас идёт знакомство — отвечай просто текстом, без команд. "
                      "Если хочешь начать заново — напиши /reset", chat_id)
        return

    if step == 1:
        user["profile"]["name"] = text.strip()
        user["onboarding_step"] = 2
        save_state()
        send_telegram("Приятно познакомиться, " + user["profile"]["name"] + "! 🎯\n\n"
                      "Какая у тебя цель в беге?\n"
                      "(например: пробежать полумарафон, похудеть, улучшить результат на 10К)", chat_id)
    elif step == 2:
        user["profile"]["goal"] = text.strip()
        user["onboarding_step"] = 3
        save_state()
        send_telegram("🔐 Для работы с Garmin нужны твои учётные данные.\n\n"
                      "Напиши свой email от Garmin Connect:", chat_id)
    elif step == 3:
        if "@" not in text:
            send_telegram("❌ Это не похоже на email. Попробуй ещё раз:", chat_id)
            return
        user["garmin_credentials"] = {"email": text.strip(), "password": ""}
        user["onboarding_step"] = 4
        save_state()
        send_telegram("✅ Email сохранён.\n\nТеперь напиши пароль от Garmin:", chat_id)
    elif step == 4:
        if len(text.strip()) < 6:
            send_telegram("❌ Пароль слишком короткий. Попробуй ещё раз:", chat_id)
            return
        user["garmin_credentials"]["password"] = text.strip()
        user["onboarding_step"] = 5
        save_state()
        send_telegram("🏋️ Какой инвентарь у тебя есть? (можно несколько)\n\n"
                      "1️⃣ Ничего (только вес тела)\n"
                      "2️⃣ Резинки/эспандеры\n"
                      "3️⃣ Гантели\n"
                      "4️⃣ Турник/брусья\n"
                      "5️⃣ Штанга/стойки\n"
                      "6️⃣ Полноценный зал\n\n"
                      "Напиши цифры через запятую, например: 1, 3", chat_id)
    elif step == 5:
        inventory_map = {"1": "ничего", "2": "резинки", "3": "гантели", "4": "турник", "5": "штанга", "6": "зал"}
        inventory = [inventory_map[n] for n in text.replace(",", " ").split() if n in inventory_map]
        if not inventory:
            inventory = ["ничего"]
        user["profile"]["inventory"] = inventory
        user["onboarding_step"] = 6
        save_state()
        send_telegram("💪 Что качаем в приоритете?\n\n"
                      "1️⃣ Верх (спина, грудь, руки, плечи)\n"
                      "2️⃣ Кор (пресс, поясница)\n"
                      "3️⃣ Низ (ноги, ягодицы)\n"
                      "4️⃣ Комплекс (всё тело)\n\n"
                      "⚠️ После тяжёлых беговых дней (среда, воскресенье) я автоматически "
                      "ставлю только верх + кор, чтобы ноги успели восстановиться.\n\n"
                      "Напиши цифры, например: 1, 2", chat_id)
    elif step == 6:
        priority_map = {"1": "верх", "2": "кор", "3": "низ", "4": "комплекс"}
        priority = [priority_map[n] for n in text.replace(",", " ").split() if n in priority_map]
        if not priority:
            priority = ["верх", "кор"]
        user["profile"]["priority"] = "+".join(priority)
        user["onboarding_step"] = 7
        save_state()
        send_telegram("📊 Какой у тебя уровень?\n\n"
                      "1️⃣ Начинающий (бегаю меньше года)\n"
                      "2️⃣ Средний (бегаю 1-3 года)\n"
                      "3️⃣ Продвинутый (бегаю 3+ года)", chat_id)
    elif step == 7:
        level_map = {"1": "начинающий", "2": "средний", "3": "продвинутый"}
        user["profile"]["level"] = level_map.get(text.strip(), "начинающий")
        user["onboarding_step"] = 8
        save_state()
        send_telegram("📅 Хочешь стандартную структуру недели или задать свою?\n\n"
                      "Стандартная:\n"
                      "ПН: Силовая верх+кор\n"
                      "ВТ: Восстановительный бег\n"
                      "СР: Качественная (интервалы/темповая/горки)\n"
                      "ЧТ: Силовая верх+кор\n"
                      "ПТ: Лёгкий бег\n"
                      "СБ: Кардио\n"
                      "ВС: Длительный\n\n"
                      "Напиши 'стандарт' или опиши свою (например: 'ПН отдых, ВТ легкий бег, ...')", chat_id)
    elif step == 8:
        if text.lower().strip() == "стандарт":
            user["week_structure"] = None
            finish_onboarding(user, chat_id)
        else:
            structure = parse_structure(text)
            warnings = validate_structure(structure, user)
            if warnings:
                send_telegram("⚠️ Вижу несколько моментов:\n\n" + "\n".join(warnings) +
                              "\n\nВсё равно применить? (Да / Нет)", chat_id)
                user["pending_structure"] = structure
                user["onboarding_step"] = 9
                save_state()
            else:
                user["week_structure"] = structure
                finish_onboarding(user, chat_id)
    elif step == 9:
        if text.lower().strip() in ["да", "yes", "ок", "ok"]:
            user["week_structure"] = user.get("pending_structure")
        else:
            user["week_structure"] = None
        finish_onboarding(user, chat_id)


# ===================== ЕСТЕСТВЕННЫЙ ЯЗЫК =====================
def find_day_in_text(text_lower):
    for day_name, day_full in DAY_FULL.items():
        if day_name.lower() in text_lower or day_full in text_lower:
            return day_name
    return None


def set_day_type(user, chat_id, day_name, wtype, note=""):
    plan = user.get("plan_week") or {}
    days = plan.get("days") or []
    if len(days) < 7:
        send_telegram("Плана на неделю ещё нет. Напиши /newweek.", chat_id)
        return
    idx = DAY_NAMES.index(day_name)
    b = get_baselines(user)
    hr = get_hr_for_type(b, wtype)
    pace = get_pace_for_type(b, wtype)
    old = days[idx]["type"]
    details = note or "Поменяно по запросу."
    if wtype == "Ходьба" and not note:
        details = "Спокойная ходьба на улице или дорожке. Дыши ровно, можешь разговаривать."
    days[idx] = {
        "day": day_name,
        "type": wtype,
        "duration": days[idx].get("duration", 40) if wtype != "Отдых" else 0,
        "hr": str(hr[0]) + "-" + str(hr[1]) if hr else "",
        "pace": sec_to_pace(pace) if pace else "",
        "details": details,
    }
    user["plan_week"] = plan
    save_state()
    send_telegram("✅ " + day_name + ": было " + old + " → стало " + wtype + "\n\n" + render_week(plan), chat_id)


def handle_natural_language(user, chat_id, text):
    text_lower = text.lower()

    if "ходьб" in text_lower or "прогулк" in text_lower:
        day_name = find_day_in_text(text_lower)
        if day_name:
            set_day_type(user, chat_id, day_name, "Ходьба")
            return
        if "замени" in text_lower or "вместо" in text_lower or "сегодня" in text_lower:
            set_day_type(user, chat_id, DAY_NAMES[now().weekday()], "Ходьба")
            return

    sick_words = ["болею", "заболел", "заболела", "температура", "травма", "плохо себя чувствую"]
    if any(word in text_lower for word in sick_words):
        plan = user.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) >= 7:
            idx = now().weekday()
            current = days[idx]["type"]
            if current in RUN_TYPES:
                set_day_type(user, chat_id, DAY_NAMES[idx], "Ходьба",
                             note="Болезнь/усталость: бег заменён на спокойную ходьбу. Если нужен полный отдых — напиши 'пропускаю'.")
                return
        send_telegram("🤒 Понял, болеешь. Сегодняшний бег заменю на спокойную ходьбу, "
                      "если хочешь полный отдых — напиши 'пропускаю'. Выздоравливай!", chat_id)
        return

    skip_words = ["пропускаю", "отмена", "не буду", "отдыхаю", "отменить", "устал"]
    if any(word in text_lower for word in skip_words):
        plan = user.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана на неделю ещё нет.", chat_id)
            return
        today_idx = now().weekday()
        old_type = days[today_idx]["type"]
        days[today_idx] = {"day": DAY_NAMES[today_idx], "type": "Отдых", "duration": 0,
                           "hr": "", "pace": "", "details": "Отдых по запросу."}
        user["plan_week"] = plan
        save_state()
        send_telegram("✅ Сегодня (" + DAY_NAMES[today_idx] + ") — отдых (было: " + old_type + ")", chat_id)
        return

    if "длительн" in text_lower and ("суббот" in text_lower or "сб " in text_lower or text_lower.endswith("сб")):
        plan = user.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана нет.", chat_id)
            return
        days[4] = {"day": "ПТ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых перед длительной."}
        long_run = dict(days[6])
        days[5] = long_run
        days[5]["day"] = "СБ"
        days[6] = {"day": "ВС", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Восстановление после длительной."}
        user["plan_week"] = plan
        save_state()
        send_telegram("✅ Длительная перенесена на субботу. Воскресенье — отдых.\n\n" + render_week(plan), chat_id)
        return

    add_words = ["добавь", "добавить", "хочу"]
    workout_words = ["легкий бег", "лёгкий бег", "кардио", "силовую", "силовая", "ходьбу", "ходьба"]
    if any(word in text_lower for word in add_words) and any(w in text_lower for w in workout_words):
        plan = user.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана нет.", chat_id)
            return
        today_idx = now().weekday()
        if days[today_idx]["type"] != "Отдых":
            send_telegram("⚠️ Сегодня уже есть тренировка: " + days[today_idx]["type"] +
                          ". Точно хочешь добавить ещё одну? Напиши 'да, добавь'.", chat_id)
            user["vars"] = {"confirm_add": True}
            save_state()
            return
        if "кардио" in text_lower:
            wtype = "Кардио"
        elif "силов" in text_lower:
            wtype = "Силовая"
        elif "ходьб" in text_lower:
            wtype = "Ходьба"
        else:
            wtype = "Бег легко"
        b = get_baselines(user)
        hr = get_hr_for_type(b, wtype)
        days[today_idx] = {"day": DAY_NAMES[today_idx], "type": wtype, "duration": 40,
                           "hr": str(hr[0]) + "-" + str(hr[1]) if hr else "", "pace": "",
                           "details": "Добавлено по запросу."}
        user["plan_week"] = plan
        save_state()
        send_telegram("✅ Добавлено: " + wtype + "\n\n" + render_week(plan), chat_id)
        return

    if "структур" in text_lower:
        structure = parse_structure(text)
        warnings = validate_structure(structure, user)
        if warnings:
            send_telegram("📋 Предлагаю такую структуру:\n\n" +
                          "\n".join(d["day"] + ": " + d["type"] for d in structure) +
                          "\n\n⚠️ Но есть моменты:\n" + "\n".join(warnings) +
                          "\n\nПрименить? (Да / Нет)", chat_id)
            user["pending_structure"] = structure
            user["vars"] = {"confirm_structure": True}
            save_state()
        else:
            user["week_structure"] = structure
            save_state()
            send_telegram("✅ Структура сохранена:\n\n" +
                          "\n".join(d["day"] + ": " + d["type"] for d in structure) +
                          "\n\nБуду использовать её при генерации планов.", chat_id)
        return

    prompt = ("Вопрос спортсмена: " + text + "\n"
              "Его цель: " + (user.get("profile", {}).get("goal") or "не задана") + "\n"
              "Восстановление: " + recovery_text(user) + "\n"
              "Последние тренировки: " + recent_summary(user) + "\n"
              "Фокус недели: " + str((user.get("plan_week") or {}).get("focus") or "не задан") + "\n\n"
              "Ответь по шаблону:\n\n💬 ОТВЕТ\n<2-4 предложения>\n\n🎯 ЧТО ДЕЛАТЬ\n• <шаг>\n• <шаг>")
    send_telegram(ask_gigachat(prompt), chat_id)


def recovery_text(user):
    rec = user.get("recovery") or {}
    if not rec:
        return "нет данных"
    parts = []
    if rec.get("sleep_h"):
        parts.append("сон " + str(rec["sleep_h"]) + " ч")
    if rec.get("hrv"):
        s = "HRV " + str(rec["hrv"]) + " мс"
        if rec.get("hrv_base"):
            s += " (норма " + str(rec["hrv_base"]) + ")"
        parts.append(s)
    if rec.get("rhr"):
        s = "пульс покоя " + str(rec["rhr"])
        if rec.get("rhr_base"):
            s += " (обычно " + str(rec["rhr_base"]) + ")"
        parts.append(s)
    return ", ".join(parts) if parts else "нет данных"


def recent_summary(user):
    runs = user.get("runs") or []
    if not runs:
        return "нет данных"
    out = []
    for r in runs[-5:]:
        out.append(str(r.get("date")) + ": " + str(r.get("dist")) + " км за " +
                   mmss((r.get("dur") or 0) * 60) + ", ср. пульс " + str(r.get("hr")))
    return "; ".join(out)


# ===================== КОМАНДЫ =====================
HELP = ("🤖 ВСЕ КОМАНДЫ\n\n"
        "📅 /week — план на неделю\n"
        "🔄 /newweek — пересобрать неделю\n"
        "🌙 /tomorrow — что завтра\n"
        "💧 /water — количество воды\n\n"
        "🏃 /last — последняя тренировка\n"
        "📋 /history — список последних тренировок\n"
        "🔍 /run <дата> — детали по дате (например, /run 25.10)\n\n"
        "🎯 /set_goal <текст> — задать цель\n"
        "🎯 /my_goal — моя цель\n\n"
        "📋 /set_structure <текст> — структура недели\n"
        "🔄 /reset_structure — сбросить структуру к стандартной\n"
        "🏋️ /set_inventory <текст> — обновить инвентарь\n\n"
        "🔍 /garmin_status — статус Garmin\n\n"
        "📥 /import_history — импорт 30 тренировок\n"
        "🏁 /race <дата> <дистанция> — режим соревнований\n\n"
        "🩺 /health — восстановление\n"
        "🔍 /check — проверить Garmin\n"
        "⚙️ /status — диагностика\n"
        "🔄 /reset — начать знакомство заново\n\n"
        "Можно писать текстом: 'пропускаю', 'болею', 'ходьба в пятницу', "
        "'перенеси длительную на субботу', 'добавь кардио'")


def handle_update(update):
    # ===================== CALLBACK (кнопки) =====================
    if "callback_query" in update:
        cb = update["callback_query"]
        tg_api("answerCallbackQuery", {"callback_query_id": cb["id"]})
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        user = get_user(chat_id)
        data = cb.get("data", "")

        if data == "water_custom":
            user["vars"] = {"waiting_water": True}
            save_state()
            send_telegram("Напиши число — сколько мл выпил.", chat_id)
        elif data.startswith("water_"):
            try:
                amount = int(data.split("_")[1])
            except Exception:
                return
            w = add_water(user, amount)
            left = max(0, int(w["target"]) - int(w["amount"]))
            edit_telegram(msg["chat"]["id"], msg["message_id"],
                          "✅ Записано " + str(amount) + " мл\nОсталось: " + str(left) + " мл")
        elif data == "confirm_tomorrow":
            plan = user.get("plan_week") or {}
            days = plan.get("days") or []
            idx = (now().weekday() + 1) % 7
            if idx < len(days) and days[idx]["type"] == "Отдых":
                edit_telegram(msg["chat"]["id"], msg["message_id"],
                              "👍 Хорошего отдыха! Восстановление — часть прогресса.")
            else:
                edit_telegram(msg["chat"]["id"], msg["message_id"],
                              "✅ Отлично! Увидимся завтра на тренировке.")
        elif data == "skip_tomorrow":
            plan = user.get("plan_week") or {}
            days = plan.get("days") or []
            idx = (now().weekday() + 1) % 7
            if idx < len(days):
                days[idx] = {"day": DAY_NAMES[idx], "type": "Отдых", "duration": 0,
                             "hr": "", "pace": "", "details": "Пропущено по кнопке."}
                user["plan_week"] = plan
                save_state()
                edit_telegram(msg["chat"]["id"], msg["message_id"], "⏸ Завтра — отдых.")
        elif data == "move_tomorrow":
            edit_telegram(msg["chat"]["id"], msg["message_id"],
                          "🔄 Напиши, куда перенести: 'перенеси на пятницу' или 'перенеси длительную на субботу'")
        return

    # ===================== СООБЩЕНИЕ =====================
    msg = update.get("message") or {}
    text = (msg.get("text") or "").strip()
    if not text:
        return
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    user = get_user(chat_id)

    # Онбординг
    if not user.get("onboarding_done"):
        if text.lower().strip() in ("/start", "/reset", "сброс", "заново"):
            start_onboarding(chat_id)
            return
        handle_onboarding(chat_id, text)
        return

    # Подтверждение добавления тренировки
    if (user.get("vars") or {}).get("confirm_add") and text.lower() in ["да", "да добавь", "добавь"]:
        user["vars"] = {}
        plan = user.get("plan_week") or {}
        days = plan.get("days") or []
        today_idx = now().weekday()
        if today_idx < len(days):
            days[today_idx] = {"day": DAY_NAMES[today_idx], "type": "Кардио", "duration": 30,
                               "hr": "120-135", "pace": "", "details": "Добавлено по запросу."}
            user["plan_week"] = plan
            save_state()
            send_telegram("✅ Добавлено: Кардио 30 мин\n\n" + render_week(plan), chat_id)
        return

    # Подтверждение структуры
    if (user.get("vars") or {}).get("confirm_structure") and text.lower() in ["да", "yes", "ок", "ok"]:
        user["week_structure"] = user.get("pending_structure")
        if "pending_structure" in user:
            del user["pending_structure"]
        user["vars"] = {}
        save_state()
        send_telegram("✅ Структура сохранена. Буду использовать её при генерации планов.", chat_id)
        return

    # Ввод количества воды
    if (user.get("vars") or {}).get("waiting_water"):
        user["vars"] = {}
        save_state()
        if text.isdigit():
            w = add_water(user, int(text))
            send_telegram("✅ Записано " + text + " мл\nВсего: " + str(w["amount"]) + " из " + str(w["target"]) + " мл", chat_id)
        else:
            send_telegram("Это не число.", chat_id)
        return

    # ===================== КОМАНДЫ =====================
    if text == "/reset":
        start_onboarding(chat_id)

    elif text.startswith("/set_goal"):
        goal = text[len("/set_goal"):].strip()
        if goal:
            user["profile"]["goal"] = goal
            save_state()
            send_telegram("✅ Цель сохранена: " + goal, chat_id)
        else:
            send_telegram("Напиши так: /set_goal пробежать полумарафон за 2 часа", chat_id)

    elif text == "/my_goal":
        send_telegram("🎯 Цель: " + (user.get("profile", {}).get("goal") or "не задана"), chat_id)

    elif text == "/water":
        w = get_water(user)
        left = max(0, int(w["target"]) - int(w["amount"]))
        send_telegram("💧 ВОДА СЕГОДНЯ\n\nВыпито: " + str(w["amount"]) + " мл\nНорма: " +
                      str(w["target"]) + " мл\nОсталось: " + str(left) + " мл",
                      chat_id, reply_markup=water_markup())

    elif text == "/week":
        send_telegram(render_week(user.get("plan_week")), chat_id)

    elif text == "/tomorrow":
        send_tomorrow_reminder(user, chat_id)

    elif text == "/newweek":
        send_telegram("⏳ Пересобираю неделю...", chat_id)
        try:
            race = check_race_mode(user)
            if race == "taper":
                plan = build_taper_week(user)
            elif race == "recovery":
                plan = build_recovery_week(user)
            else:
                plan = build_week_plan(user)
            if plan:
                commit_week_plan(user, plan)
                send_telegram(render_week(plan), chat_id)
            else:
                send_telegram("⚠️ Не удалось собрать план: нужно минимум 3 тренировки с пульсом. Сделай /import_history.", chat_id)
        except Exception as e:
            print("Ошибка /newweek:", e)
            import traceback
            traceback.print_exc()
            send_telegram("❌ Ошибка при сборке недели: " + str(e)[:200], chat_id)

    elif text == "/reset_structure":
        user["week_structure"] = None
        if "pending_structure" in user:
            del user["pending_structure"]
        save_state()
        send_telegram("✅ Структура сброшена к стандартной. Напиши /newweek для пересборки.", chat_id)

    elif text.startswith("/set_structure"):
        structure_text = text[len("/set_structure"):].strip()
        if structure_text:
            structure = parse_structure(structure_text)
            warnings = validate_structure(structure, user)
            if warnings:
                send_telegram("📋 Предлагаю такую структуру:\n\n" +
                              "\n".join(d["day"] + ": " + d["type"] for d in structure) +
                              "\n\n⚠️ Но есть моменты:\n" + "\n".join(warnings) +
                              "\n\nПрименить? (Да / Нет)", chat_id)
                user["pending_structure"] = structure
                user["vars"] = {"confirm_structure": True}
                save_state()
            else:
                user["week_structure"] = structure
                save_state()
                send_telegram("✅ Структура сохранена:\n\n" +
                              "\n".join(d["day"] + ": " + d["type"] for d in structure), chat_id)
        else:
            send_telegram("Напиши так: /set_structure ПН отдых, ВТ легкий бег, СР силовая, ...", chat_id)

    elif text.startswith("/set_inventory"):
        inventory_text = text[len("/set_inventory"):].strip()
        if inventory_text:
            user["profile"]["inventory"] = [x.strip() for x in inventory_text.split(",")]
            save_state()
            send_telegram("✅ Инвентарь обновлён: " + ", ".join(user["profile"]["inventory"]), chat_id)
        else:
            send_telegram("Напиши так: /set_inventory гантели, резинки", chat_id)

    elif text == "/garmin_status":
        creds = user.get("garmin_credentials")
        if creds and creds.get("email") and creds.get("password"):
            send_telegram("✅ Garmin настроен\n\nEmail: " + creds["email"] + "\nПароль: ********", chat_id)
        elif GARMIN_EMAIL and GARMIN_PASSWORD:
            send_telegram("⚠️ Используются глобальные credentials.\nРекомендую настроить свои через онбординг.", chat_id)
        else:
            send_telegram("❌ Garmin не настроен. Пройди онбординг через /reset.", chat_id)

    elif text == "/import_history":
        creds = user.get("garmin_credentials")
        if (not creds or not creds.get("email") or not creds.get("password")) and not (GARMIN_EMAIL and GARMIN_PASSWORD):
            send_telegram("❌ Сначала настрой Garmin через онбординг.", chat_id)
        else:
            send_telegram("⏳ Импортирую 30 тренировок...", chat_id)
            threading.Thread(target=import_history, args=(user, chat_id, 30), daemon=True).start()

    elif text.startswith("/race"):
        parts = text[len("/race"):].strip().split()
        if len(parts) >= 2:
            set_race_mode(user, chat_id, parts[0], " ".join(parts[1:]))
        else:
            send_telegram("Формат: /race <дата> <дистанция>\nПример: /race 15.10.2026 10км", chat_id)

    elif text == "/health":
        rec = user.get("recovery") or {}
        txt = "🩺 ВОССТАНОВЛЕНИЕ\n\n"
        if rec.get("sleep_h"):
            txt += "😴 Сон: " + str(rec["sleep_h"]) + " ч\n"
        if rec.get("hrv"):
            txt += "📉 HRV: " + str(rec["hrv"]) + " мс"
            if rec.get("hrv_base"):
                txt += " (норма " + str(rec["hrv_base"]) + ")"
            txt += "\n"
        if rec.get("rhr"):
            txt += "❤️ Пульс покоя: " + str(rec["rhr"])
            if rec.get("rhr_base"):
                txt += " (обычно " + str(rec["rhr_base"]) + ")"
            txt += "\n"
        if not rec:
            txt += "Нет данных. Сделай тренировку — бот обновит."
        send_telegram(txt, chat_id)

    elif text == "/check":
        creds = user.get("garmin_credentials")
        if (not creds or not creds.get("email") or not creds.get("password")) and not (GARMIN_EMAIL and GARMIN_PASSWORD):
            send_telegram("❌ Сначала настрой Garmin через онбординг.", chat_id)
        else:
            send_telegram("⏳ Проверяю Garmin...", chat_id)
            threading.Thread(target=check_garmin, args=(user, chat_id, True), daemon=True).start()

    elif text == "/status":
        w = get_water(user)
        b = get_baselines(user)
        runs = user.get("runs") or []
        txt = "⚙️ ДИАГНОСТИКА\n\n"
        txt += "🕒 Время: " + now().strftime("%Y-%m-%d %H:%M") + " (" + TZ_NAME + ")\n"
        txt += "💧 Вода: " + str(w["amount"]) + "/" + str(w["target"]) + " мл\n"
        txt += "🏃 Тренировок в истории: " + str(len(runs)) + "\n"
        txt += "📊 Метод расчёта: " + b["method"] + "\n"
        if b.get("easy"):
            txt += "⚡ Лёгкий: " + sec_to_pace(b["easy"]) + " /км\n"
        if b.get("tempo"):
            txt += "⚡ Темповый: " + sec_to_pace(b["tempo"]) + " /км\n"
        if b.get("interval"):
            txt += "⚡ Интервалы: " + sec_to_pace(b["interval"]) + " /км\n"
        if b.get("hr_max"):
            txt += "❤️ Макс. пульс: " + str(b["hr_max"]) + "\n"
        if b.get("hr_rest"):
            txt += "💤 Пульс покоя: " + str(b["hr_rest"]) + "\n"
        if user.get("race_date"):
            txt += "🏁 Соревнование: " + user["race_date"] + "\n"
        txt += "💾 Хранилище: " + ("GitHub Gist" if use_gist() else "локальный файл") + "\n"
        send_telegram(txt, chat_id)

    elif text == "/last":
        runs = user.get("runs") or []
        if not runs:
            send_telegram("История пуста. Сделай /import_history или пройди тренировку.", chat_id)
        else:
            last = runs[-1]
            txt = "🏃 ПОСЛЕДНЯЯ ТРЕНИРОВКА\n\n"
            txt += "📅 Дата: " + str(last.get("date", ""))[:10] + "\n"
            txt += "📏 Дистанция: " + str(last.get("dist", 0)) + " км\n"
            txt += "⏱ Время: " + dur_text(last.get("dur", 0)) + "\n"
            if last.get("pace_sec"):
                txt += "⚡ Темп: " + sec_to_pace(last["pace_sec"]) + " /км\n"
            if last.get("cadence"):
                txt += "👣 Каденс: " + str(last["cadence"]) + " ш/мин\n"
            txt += "❤️ Пульс: средний " + str(last.get("hr", "н/д"))
            if last.get("hrmax"):
                txt += " / макс " + str(last["hrmax"])
            txt += "\n"
            if last.get("power"):
                txt += "⚡ Мощность: " + str(last["power"]) + " Вт\n"
            txt += "🔥 Калории: " + str(last.get("calories", 0)) + "\n"
            txt += "🏋️ Тип: " + str(last.get("type", "")) + "\n\n"
            send_telegram(txt, chat_id)
            
            goal = user.get("profile", {}).get("goal") or "не задана"
            prompt = ("Глобальная цель (только для контекста, НЕ сравнивай с ней): " + goal + "\n"
                      "Тренировка:\n" + txt + "\n\n"
                      "Дай разбор: что получилось, над чем работать (включая каденс и мощность, если есть). "
                      "НЕ сравнивай с глобальной целью — она долгосрочная. "
                      "Рекомендация на следующую тренировку.")
            send_telegram(ask_gigachat(prompt), chat_id)

    elif text == "/history":
        runs = user.get("runs") or []
        if not runs:
            send_telegram("История пуста. Сделай /import_history.", chat_id)
        else:
            txt = "📋 ПОСЛЕДНИЕ ТРЕНИРОВКИ\n\n"
            recent = runs[-5:]
            for i, r in enumerate(recent, 1):
                date_str = str(r.get("date", ""))[5:10]
                dist = r.get("dist", 0)
                pace = sec_to_pace(r["pace_sec"]) if r.get("pace_sec") else "н/д"
                txt += str(i) + ". " + date_str + " — " + str(dist) + " км (" + pace + " /км)\n"
            txt += "\nНапиши /run <дата> (например, /run 25.10), чтобы узнать подробности."
            send_telegram(txt, chat_id)

    elif text.startswith("/run"):
        date_arg = text[len("/run"):].strip()
        if not date_arg:
            send_telegram("Напиши дату: /run 25.10 или /run 2023-10-25", chat_id)
        else:
            runs = user.get("runs") or []
            search_str = date_arg.replace('.', '-')
            if '.' in date_arg and len(date_arg) == 5:
                d, m = date_arg.split('.')
                search_str = f"-{m}-{d}"
            
            found = None
            for r in reversed(runs):
                if search_str in str(r.get("date", "")):
                    found = r
                    break
            
            if found:
                txt = "🏃 ТРЕНИРОВКА " + str(found.get("date", ""))[:10] + "\n\n"
                txt += "📏 Дистанция: " + str(found.get("dist", 0)) + " км\n"
                txt += "⏱ Время: " + dur_text(found.get("dur", 0)) + "\n"
                if found.get("pace_sec"):
                    txt += "⚡ Темп: " + sec_to_pace(found["pace_sec"]) + " /км\n"
                if found.get("cadence"):
                    txt += "👣 Каденс: " + str(found["cadence"]) + " ш/мин\n"
                txt += "❤️ Пульс: средний " + str(found.get("hr", "н/д"))
                if found.get("hrmax"):
                    txt += " / макс " + str(found["hrmax"])
                txt += "\n"
                if found.get("power"):
                    txt += "⚡ Мощность: " + str(found["power"]) + " Вт\n"
                txt += "🔥 Калории: " + str(found.get("calories", 0)) + "\n"
                txt += "🏋️ Тип: " + str(found.get("type", "")) + "\n\n"
                send_telegram(txt, chat_id)
                
                goal = user.get("profile", {}).get("goal") or "не задана"
                prompt = ("Глобальная цель (только для контекста, НЕ сравнивай с ней): " + goal + "\n"
                          "Тренировка:\n" + txt + "\n\n"
                          "Дай разбор: что получилось, над чем работать. "
                          "НЕ сравнивай с глобальной целью — она долгосрочная. "
                          "Рекомендация.")
                send_telegram(ask_gigachat(prompt), chat_id)
            else:
                send_telegram("Не нашёл тренировку на эту дату. Посмотри доступные через /history.", chat_id)

    elif text in ("/help", "/start"):
        send_telegram(HELP, chat_id)

    elif text.startswith("/"):
        send_telegram("Не знаю такую команду. Список: /help", chat_id)

    else:
        handle_natural_language(user, chat_id, text)


# ===================== WEBHOOK + FLASK =====================
app = Flask(__name__)


@app.route("/")
@app.route("/health")
def health():
    return "OK", 200


@app.route("/webhook/<token>", methods=["POST"])
def webhook(token):
    if token != TELEGRAM_BOT_TOKEN:
        return "Unauthorized", 401
    try:
        update = request.get_json(force=True, silent=True) or {}
        print("Webhook получил update:", update.get("update_id"))

        def safe_handle():
            try:
                handle_update(update)
            except Exception as e:
                print("=== ОШИБКА В handle_update ===")
                print(e)
                import traceback
                traceback.print_exc()

        threading.Thread(target=safe_handle, daemon=True).start()
        return "OK", 200
    except Exception as e:
        print("Webhook ошибка:", e)
        import traceback
        traceback.print_exc()
        return "Error", 500


def setup_webhook():
    url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/setWebhook"
    webhook_url = WEBHOOK_BASE + "/webhook/" + TELEGRAM_BOT_TOKEN
    try:
        r = requests.post(url, json={"url": webhook_url,
                                     "allowed_updates": ["message", "callback_query"]}, timeout=30)
        print("Webhook setup:", r.json().get("ok"), r.json().get("description", ""))
    except Exception as e:
        print("Webhook setup ошибка:", e)


def safe_scheduler():
    try:
        scheduler()
    except Exception as e:
        print("Планировщик упал:", e)
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    load_state()
    print("Состояние загружено, настраиваю меню...")
    try:
        set_menu()
        print("Меню настроено")
    except Exception as e:
        print("Ошибка настройки меню:", e)
        import traceback
        traceback.print_exc()

    threading.Thread(target=safe_scheduler, daemon=True).start()
    print("Планировщик запущен (поток)")

    setup_webhook()

    print("Веб-сервер на порту", PORT)
    app.run(host="0.0.0.0", port=PORT)
