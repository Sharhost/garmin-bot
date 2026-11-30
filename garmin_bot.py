import os
import re
import json
import time
import uuid
import glob
import math
import random
import threading
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
import urllib3
import garminconnect
from flask import Flask

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===================== НАСТРОЙКИ =====================
GARMIN_EMAIL = os.getenv("GARMIN_EMAIL", "")
GARMIN_PASSWORD = os.getenv("GARMIN_PASSWORD", "")
GIGACHAT_AUTH_KEY = os.getenv("GIGACHAT_AUTH_KEY", "")
GIGACHAT_MODEL = os.getenv("GIGACHAT_MODEL", "GigaChat-2")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", ""))
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GIST_ID = os.getenv("GIST_ID", "")
TZ_NAME = os.getenv("TZ_NAME", "Europe/Moscow")
TZ = ZoneInfo(TZ_NAME)
PORT = int(os.getenv("PORT", "10000"))

WATER_HOURS = [9, 12, 15, 18, 21]
GARMIN_HOURS = [8, 11, 14, 17, 20]
MORNING_HOUR = 7
EVENING_HOUR, EVENING_MIN = 20, 30
BASE_WATER = 2000
ADJUST_COOLDOWN_H = 20

DAY_NAMES = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
DAY_FULL = {"ПН": "понедельник", "ВТ": "вторник", "СР": "среда", "ЧТ": "четверг",
            "ПТ": "пятница", "СБ": "суббота", "ВС": "воскресенье"}

# Типы тренировок и их параметры
WORKOUT_TYPES = {
    "Отдых": {"emoji": "🛌", "hr_pct": None, "pace_key": None},
    "Восстановительный": {"emoji": "🟦", "hr_pct": (0.55, 0.65), "pace_key": "easy_minus"},
    "Бег легко": {"emoji": "🟢", "hr_pct": (0.65, 0.75), "pace_key": "easy"},
    "Длительный": {"emoji": "🏃", "hr_pct": (0.65, 0.72), "pace_key": "easy_plus"},
    "Темповый": {"emoji": "🟠", "hr_pct": (0.85, 0.90), "pace_key": "tempo"},
    "Интервалы": {"emoji": "🔴", "hr_pct": (0.92, 0.95), "pace_key": "interval"},
    "Горки": {"emoji": "🏔", "hr_pct": (0.90, 0.95), "pace_key": "hill"},
    "Силовая верх+кор": {"emoji": "💪", "hr_pct": None, "pace_key": None},
    "Кардио": {"emoji": "🚴", "hr_pct": (0.60, 0.70), "pace_key": None},
}

# Фиксированная структура недели
WEEK_STRUCTURE = [
    {"day": "ПН", "type": "Силовая верх+кор", "duration": (25, 35)},
    {"day": "ВТ", "type": "Восстановительный", "duration": (40, 50)},
    {"day": "СР", "type": "QUALITY", "duration": (50, 70)},  # Качественная (меняется)
    {"day": "ЧТ", "type": "Силовая верх+кор", "duration": (40, 50)},
    {"day": "ПТ", "type": "Бег легко", "duration": (40, 50)},
    {"day": "СБ", "type": "Кардио", "duration": (20, 40)},
    {"day": "ВС", "type": "Длительный", "duration": (60, 90)},
]

QUALITY_TYPES = ["Интервалы", "Темповый", "Горки"]

SBU_EXERCISES = [
    "захлёсты голени", "высокое бедро", "олений бег", "прыжки на одной ноге",
    "скакания", "бег с высоким подниманием бедра", "многоскоки",
    "бег приставными шагами", "ускорения с пятки", "бег спиной вперёд"
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_STATE = os.path.join(BASE_DIR, "state.json")
TOKEN_DIR = os.path.join(tempfile.gettempdir(), "garmin_tokens")
GIST_URL = "https://api.github.com/gists/" + GIST_ID
LOCK = threading.Lock()

DEFAULT_STATE = {
    "processed": [], "runs": [], "rhr_hist": [],
    "water": {"date": "", "amount": 0, "target": BASE_WATER},
    "profile": {"goal": ""},
    "plan_week": {}, "plan_month": {}, "plan_backup": {},
    "recovery": {}, "vars": {},
    "water_sent": [], "garmin_done": [], "morning_done": [], "plan_done": [], "eve_done": [],
    "tg_offset": 0, "garmin_tokens": {},
    "last_adjust": "", "last_check": "", "last_error": "",
    "last_quality": None,  # Последняя качественная работа
    "race_mode": None,  # Режим соревнований
    "race_date": None,
}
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
        base.update(data)
    prof = json.loads(json.dumps(DEFAULT_STATE["profile"]))
    prof.update(base.get("profile") or {})
    base["profile"] = prof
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


def send_telegram(text, chat_id=None, reply_markup=None, mono=False):
    chat_id = chat_id or TELEGRAM_CHAT_ID
    text = str(text)
    if mono and len(text) <= 3500:
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if tg_api("sendMessage", payload).get("ok"):
            return
    parts = [text[i:i + 3500] for i in range(0, len(text), 3500)] or ["(пусто)"]
    for i, part in enumerate(parts):
        payload = {"chat_id": chat_id, "text": part}
        if reply_markup and i == len(parts) - 1:
            payload["reply_markup"] = reply_markup
        tg_api("sendMessage", payload)


def edit_telegram(chat_id, message_id, text):
    tg_api("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": str(text)[:3500]})


MENU = [
    ("start", "Запуск и описание бота"),
    ("help", "Все команды"),
    ("week", "План на неделю"),
    ("month", "План на месяц"),
    ("tomorrow", "Что завтра"),
    ("newweek", "Пересобрать неделю"),
    ("undo_plan", "Вернуть план"),
    ("water", "Вода сегодня"),
    ("set_goal", "Задать цель"),
    ("my_goal", "Моя цель"),
    ("import_history", "Импорт 30 тренировок"),
    ("race", "Режим соревнований"),
]


def set_menu():
    tg_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in MENU]})


# ===================== GIGACHAT =====================
_giga = {"token": None, "exp": 0}

SYSTEM = ("Ты опытный беговой тренер. Отвечай на русском. "
          "НЕ используй markdown. Каждый раздел начинай с эмодзи и ЗАГЛАВНЫХ. "
          "Пункты начинай с •. Пиши коротко. Используй ТОЛЬКО переданные цифры.")

JSON_SYSTEM = ("Отвечай ТОЛЬКО валидным JSON без пояснений и markdown. Все строки на русском.")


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


def extract_json(text):
    s = str(text).strip()
    s = re.sub(r"^```[a-zA-Z]*", "", s).strip()
    s = s.replace("```", "").strip()
    a, b = s.find("{"), s.rfind("}")
    if a == -1 or b == -1:
        return None
    s = s[a:b + 1]
    for candidate in (s, re.sub(r",\s*([}\]])", r"\1", s)):
        try:
            return json.loads(candidate)
        except Exception:
            continue
    return None


# ===================== РАСЧЁТ ТЕМПОВ (РЕГРЕССИЯ) =====================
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


def get_baselines():
    runs = STATE.get("runs") or []
    data = [(r["hr"], r["pace_sec"]) for r in runs
            if r.get("type") == "Бег" and isinstance(r.get("hr"), (int, float))
            and r.get("pace_sec") and r["hr"] > 60]

    hr_max = 0
    mx = [r.get("hrmax") for r in runs if isinstance(r.get("hrmax"), (int, float)) and r.get("hrmax") > 120]
    if mx:
        hr_max = max(mx)

    hr_rest = 0
    hist = STATE.get("rhr_hist") or []
    if hist:
        hr_rest = int(hist[-1].get("v") or 0)

    result = {"easy": 0, "tempo": 0, "interval": 0, "long": 0, "hill": 0, "recovery": 0,
              "hr_max": hr_max, "hr_rest": hr_rest, "count": len(runs),
              "method": "нет данных", "r2": 0}

    if len(data) < 3:
        result["method"] = f"мало данных ({len(data)} точек)"
        return result

    data.sort()
    hr_values = [d[0] for d in data]
    pace_values = [d[1] for d in data]
    hr_range = max(hr_values) - min(hr_values)

    if hr_range < 15:
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        result.update({
            "easy": median_pace, "tempo": median_pace - 20, "interval": median_pace - 35,
            "long": median_pace + 15, "hill": median_pace - 30, "recovery": median_pace + 30,
            "method": "медиана (малый разброс)",
        })
        return result

    slope, intercept, r2 = linear_regression(hr_values, pace_values)
    if slope is None or r2 < 0.3:
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        result.update({
            "easy": median_pace, "tempo": median_pace - 20, "interval": median_pace - 35,
            "long": median_pace + 15, "hill": median_pace - 30, "recovery": median_pace + 30,
            "method": "медиана (регрессия ненадёжна)", "r2": r2,
        })
        return result

    def pace_at_hr(hr):
        return int(round(slope * hr + intercept))

    if hr_max and hr_rest and hr_max > hr_rest:
        def k(f):
            return int(round((hr_rest + f * (hr_max - hr_rest)) / 5.0) * 5)
        hr_zones = {
            "recovery": (k(0.55), k(0.65)),
            "easy": (k(0.65), k(0.75)),
            "long": (k(0.65), k(0.72)),
            "tempo": (k(0.85), k(0.90)),
            "interval": (k(0.92), k(0.95)),
            "hill": (k(0.90), k(0.95)),
        }
    else:
        median_hr = sorted(hr_values)[len(hr_values) // 2]
        hr_zones = {
            "recovery": (median_hr - 15, median_hr - 5),
            "easy": (median_hr - 5, median_hr + 10),
            "long": (median_hr - 5, median_hr + 5),
            "tempo": (median_hr + 20, median_hr + 30),
            "interval": (median_hr + 30, median_hr + 40),
            "hill": (median_hr + 25, median_hr + 35),
        }

    result.update({
        "easy": pace_at_hr((hr_zones["easy"][0] + hr_zones["easy"][1]) // 2),
        "tempo": pace_at_hr((hr_zones["tempo"][0] + hr_zones["tempo"][1]) // 2),
        "interval": pace_at_hr((hr_zones["interval"][0] + hr_zones["interval"][1]) // 2),
        "long": pace_at_hr((hr_zones["long"][0] + hr_zones["long"][1]) // 2),
        "hill": pace_at_hr((hr_zones["hill"][0] + hr_zones["hill"][1]) // 2),
        "recovery": pace_at_hr((hr_zones["recovery"][0] + hr_zones["recovery"][1]) // 2),
        "method": f"регрессия (R²={r2:.2f})", "r2": r2,
        "hr_zones": hr_zones,
    })

    # Защита от аномалий
    if result["tempo"] < result["interval"]:
        result["tempo"] = result["interval"]
    if result["easy"] < result["tempo"]:
        result["easy"] = result["tempo"] + 10
    if result["long"] < result["easy"]:
        result["long"] = result["easy"] + 10
    if result["recovery"] < result["easy"]:
        result["recovery"] = result["easy"] + 20

    return result


def get_pace_for_type(b, wtype):
    key = WORKOUT_TYPES.get(wtype, {}).get("pace_key")
    if not key or not b.get(key):
        return None
    return b[key]


def get_hr_for_type(b, wtype):
    hr_zones = b.get("hr_zones", {})
    key = WORKOUT_TYPES.get(wtype, {}).get("pace_key")
    if not key or key not in hr_zones:
        return None
    return hr_zones[key]


def baseline_text():
    b = get_baselines()
    if b["count"] < 3:
        return f"мало данных ({b['count']} тренировок)"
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
def get_median_duration(rtype):
    """Считает медианную длительность для типа тренировки из истории"""
    runs = STATE.get("runs") or []
    durations = [r["dur"] for r in runs if r.get("type") == rtype and r.get("dur")]
    if not durations:
        return None
    return sorted(durations)[len(durations) // 2]


def get_next_quality():
    """Выбирает следующую качественную работу (чередование)"""
    last = STATE.get("last_quality")
    others = [t for t in QUALITY_TYPES if t != last]
    return random.choice(others) if others else QUALITY_TYPES[0]


def generate_sbu():
    """Генерирует случайный набор СБУ"""
    exercises = random.sample(SBU_EXERCISES, min(4, len(SBU_EXERCISES)))
    return "СБУ (10 мин): " + ", ".join(exercises) + ". Каждое упражнение 30-40 сек, отдых 20 сек."


def generate_warmup(wtype, b):
    """Генерирует разминку для качественной работы"""
    pace = sec_to_pace(b["easy"]) if b.get("easy") else "лёгкий"
    return (f"Разминка 15 мин: 5 мин растяжка (ноги, спина, плечи), "
            f"10 мин лёгкий бег ({pace} /км). "
            f"{generate_sbu()} 4×100 м ускорения.")


def generate_cooldown(wtype, b):
    """Генерирует заминку"""
    return "Заминка 10 мин: лёгкий бег + растяжка."


def build_week_plan():
    """Строит план недели по фиксированной структуре"""
    b = get_baselines()
    if b["count"] < 3:
        return None

    quality_type = get_next_quality()
    STATE["last_quality"] = quality_type

    days = []
    for ws in WEEK_STRUCTURE:
        wtype = ws["type"]
        if wtype == "QUALITY":
            wtype = quality_type

        # Длительность: медиана из истории или диапазон из структуры
        median_dur = get_median_duration(wtype)
        if median_dur:
            dur_min = int(median_dur * random.uniform(0.95, 1.10))
        else:
            dur_min = random.randint(ws["duration"][0], ws["duration"][1])

        # Пульс
        hr = get_hr_for_type(b, wtype)
        hr_str = f"{hr[0]}-{hr[1]}" if hr else ""

        # Темп
        pace = get_pace_for_type(b, wtype)
        pace_str = sec_to_pace(pace) if pace else ""

        # Детали
        details = ""
        if wtype in ["Интервалы", "Темповый", "Горки"]:
            details = generate_warmup(wtype, b) + "\n"
            if wtype == "Интервалы":
                reps = random.choice([6, 8, 10])
                details += f"Основная работа: {reps}×400 м быстро (пульс {hr_str}), отдых 2 мин трусцой.\n"
            elif wtype == "Темповый":
                details += f"Основная работа: 20-25 мин в темповом темпе ({pace_str} /км, пульс {hr_str}).\n"
            elif wtype == "Горки":
                reps = random.choice([6, 8])
                details += f"Основная работа: {reps}×подъём в гору 60-90 сек (усилие 90-95%), спуск пешком.\n"
            details += generate_cooldown(wtype, b)
        elif wtype in ["Бег легко", "Восстановительный", "Длительный"]:
            details = f"Ровно, разговорный темп. Пульс {hr_str}."
        elif wtype == "Силовая верх+кор":
            details = ("Планка 3×40 сек, отжимания 3×12, тяга резинки 3×15, "
                       "скручивания 3×20, супермен 3×12. Отдых 60 сек.")
        elif wtype == "Кардио":
            details = ("Bodyweight кардио: скакалка/бёрпи/mountain climbers/jumping jacks. "
                       f"Пульс {hr_str}.")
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

    return {"week": week_key(), "days": days, "focus": f"Неделя с {quality_type.lower()} в среду"}


def render_week(plan):
    if not plan or not plan.get("days"):
        return "📅 План на неделю ещё не готов. Напиши /newweek"
    txt = f"📅 НЕДЕЛЯ {plan.get('week', '')}\n🎯 {plan.get('focus', '')}\n\n"
    for d in plan["days"]:
        emoji = WORKOUT_TYPES.get(d["type"], {}).get("emoji", "🏃")
        txt += f"{emoji} {d['day']} — {d['type']}"
        if d["type"] != "Отдых":
            txt += f" · {dur_text(d['duration'])}"
            if d.get("hr"):
                txt += f" · ❤️ {d['hr']} уд/мин"
            if d.get("pace"):
                txt += f" · ⚡ {d['pace']} /км"
        txt += "\n"
        if d.get("details"):
            for line in d["details"].split("\n"):
                txt += f"   {line}\n"
        txt += "\n"
    return txt


def generate_week():
    plan = build_week_plan()
    if plan is None:
        send_telegram("⚠️ Нужно минимум 3 тренировки для расчёта. Потренируйся ещё.")
        return {}
    STATE["plan_week"] = plan
    save_state()
    send_telegram(render_week(plan))
    return plan


# ===================== ИМПОРТ ИСТОРИИ =====================
def import_history(count=30):
    try:
        client = garmin_login()
        acts = client.get_activities(0, count) or []
        processed = set(STATE.get("processed") or [])
        runs = STATE.get("runs") or []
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

            if cat == "Бег" and isinstance(hr, (int, float)) and dur_min > 5 and dist_km > 0.5:
                pace_sec = int(round(dur_min * 60 / dist_km)) if dist_km > 0.05 else 0
                entry = {
                    "date": date_str, "dist": dist_km, "dur": dur_min,
                    "hr": hr, "hrmax": hrmax if isinstance(hrmax, (int, float)) else 0,
                    "type": cat, "pace_sec": pace_sec,
                }
                runs.append(entry)

            processed.add(aid)
            imported += 1
            time.sleep(1.5)

        STATE["processed"] = list(processed)[-500:]
        STATE["runs"] = runs[-30:]
        save_state()

        b = get_baselines()
        msg = (f"✅ Импорт завершён\n\n"
               f"📥 Обработано: {imported} тренировок\n"
               f"🏃 Беговых: {len([r for r in runs if r.get('type') == 'Бег'])}\n\n"
               f"📊 {b['method']}\n"
               f"⚡ Лёгкий: {sec_to_pace(b['easy']) if b['easy'] else 'н/д'} /км\n"
               f"⚡ Темповый: {sec_to_pace(b['tempo']) if b.get('tempo') else 'н/д'} /км\n"
               f"⚡ Интервалы: {sec_to_pace(b['interval']) if b.get('interval') else 'н/д'} /км")
        send_telegram(msg)
    except Exception as e:
        send_telegram("⚠️ Ошибка импорта: " + str(e)[:300])


# ===================== РЕЖИМ СОРЕВНОВАНИЙ =====================
def set_race_mode(date_str, distance):
    try:
        race_date = datetime.strptime(date_str, "%d.%m.%Y").replace(tzinfo=TZ)
    except:
        try:
            race_date = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ)
        except:
            send_telegram("❌ Формат даты: ДД.ММ.ГГГГ или ГГГГ-ММ-ДД")
            return

    STATE["race_mode"] = {"date": race_date.strftime("%Y-%m-%d"), "distance": distance}
    STATE["race_date"] = race_date.strftime("%Y-%m-%d")
    save_state()
    send_telegram(f"🏁 Режим соревнований активирован!\n\n"
                  f"📅 Дата: {race_date.strftime('%d.%m.%Y')}\n"
                  f"🎯 Дистанция: {distance}\n\n"
                  f"За 10 дней до старта включится подводка.\n"
                  f"После гонки — неделя восстановления.")


def check_race_mode():
    if not STATE.get("race_date"):
        return None
    race_date = datetime.strptime(STATE["race_date"], "%Y-%m-%d").replace(tzinfo=TZ)
    days_until = (race_date - now()).days
    if days_until <= 10 and days_until >= 0:
        return "taper"  # Подводка
    elif days_until == 0:
        return "race"  # День гонки
    elif days_until < 0 and days_until >= -7:
        return "recovery"  # Восстановление после
    return None


def build_taper_week():
    """Неделя подводки"""
    days = [
        {"day": "ПН", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых."},
        {"day": "ВТ", "type": "Восстановительный", "duration": 30, "hr": "115-125", "pace": "", "details": "Очень легко + СБУ 5 мин."},
        {"day": "СР", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых."},
        {"day": "ЧТ", "type": "Бег легко", "duration": 25, "hr": "125-135", "pace": "", "details": "20 мин легко + 3×100 м ускорения."},
        {"day": "ПТ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых."},
        {"day": "СБ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых. Можно прогулка."},
        {"day": "ВС", "type": "Длительный", "duration": 0, "hr": "", "pace": "", "details": f"🏁 ГОНКА {STATE['race_mode']['distance']}!"},
    ]
    return {"week": week_key(), "days": days, "focus": "Подводка к соревнованиям"}


def build_recovery_week():
    """Неделя восстановления после гонки"""
    days = [
        {"day": "ПН", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Полный отдых."},
        {"day": "ВТ", "type": "Восстановительный", "duration": 30, "hr": "115-125", "pace": "", "details": "Очень легко."},
        {"day": "СР", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых или прогулка."},
        {"day": "ЧТ", "type": "Бег легко", "duration": 35, "hr": "125-135", "pace": "", "details": "Лёгкий бег."},
        {"day": "ПТ", "type": "Силовая верх+кор", "duration": 30, "hr": "", "pace": "", "details": "Лёгкая силовая."},
        {"day": "СБ", "type": "Кардио", "duration": 30, "hr": "120-130", "pace": "", "details": "Лёгкое кардио."},
        {"day": "ВС", "type": "Бег легко", "duration": 50, "hr": "130-140", "pace": "", "details": "Лёгкий бег."},
    ]
    return {"week": week_key(), "days": days, "focus": "Восстановление после гонки"}


# ===================== GARMIN =====================
def restore_tokens():
    os.makedirs(TOKEN_DIR, exist_ok=True)
    for name, data in (STATE.get("garmin_tokens") or {}).items():
        try:
            with open(os.path.join(TOKEN_DIR, name), "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception as e:
            print("Токен", name, ":", e)


def backup_tokens():
    tokens = {}
    for path in glob.glob(os.path.join(TOKEN_DIR, "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                tokens[os.path.basename(path)] = json.load(f)
        except Exception:
            pass
    if tokens and tokens != STATE.get("garmin_tokens"):
        STATE["garmin_tokens"] = tokens
        save_state()


def garmin_login():
    restore_tokens()
    client = garminconnect.Garmin(GARMIN_EMAIL, GARMIN_PASSWORD)
    try:
        client.login(TOKEN_DIR)
    except TypeError:
        client.login()
    except Exception as e:
        print("Вход по токенам не удался:", e)
        client.login()
    backup_tokens()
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


def get_recovery(client, date_str):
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
    hist = [x for x in (STATE.get("rhr_hist") or []) if x.get("date") != date_str]
    if rec.get("rhr"):
        hist.append({"date": date_str, "v": rec["rhr"]})
    hist = hist[-14:]
    STATE["rhr_hist"] = hist
    prev = [x["v"] for x in hist[:-1]][-7:]
    if prev and rec.get("rhr"):
        rec["rhr_base"] = int(round(sum(prev) / len(prev)))
    rec["date"] = date_str
    STATE["recovery"] = rec
    return rec


def process_activity(activity, client):
    act_id = activity.get("activityId")
    cat = get_category((activity.get("activityType") or {}).get("typeKey", ""))
    date_str = str(activity.get("startTimeLocal", "")).replace("T", " ")[:16]
    dist_km = round((activity.get("distance") or 0) / 1000.0, 2)
    dur_min = round((activity.get("duration") or 0) / 60.0, 1)
    hr = activity.get("averageHR") or "н/д"
    hrmax = activity.get("maxHR") or "н/д"
    pace = mmss((dur_min * 60) / dist_km) if dist_km > 0.05 else "н/д"

    metrics = f"🏃 {cat.upper()} · {date_str}\n\n"
    metrics += f"📏 Дистанция: {dist_km} км\n"
    metrics += f"⏱ Время: {dur_text(dur_min)}\n"
    metrics += f"⚡ Темп: {pace} /км\n"
    metrics += f"❤️ Пульс: средний {hr} / макс {hrmax}\n"

    rec = get_recovery(client, today())
    if rec.get("sleep_h"):
        metrics += f"\n😴 Сон: {rec['sleep_h']} ч\n"
    if rec.get("hrv"):
        metrics += f"📉 HRV: {rec['hrv']} мс"
        if rec.get("hrv_base"):
            metrics += f" (норма {rec['hrv_base']})"
        metrics += "\n"

    send_telegram(metrics)

    goal = (STATE.get("profile") or {}).get("goal") or "не задана"
    prompt = (f"Цель: {goal}\nТренировка:\n{metrics}\n\n"
              f"Дай краткий разбор (2-3 предложения) и рекомендацию на следующую тренировку.")
    analysis = ask_gigachat(prompt)
    send_telegram(analysis)

    if cat == "Бег" and isinstance(hr, (int, float)) and dur_min > 5:
        runs = STATE.get("runs") or []
        entry = {"date": date_str, "dist": dist_km, "dur": dur_min, "hr": hr,
                 "hrmax": hrmax if isinstance(hrmax, (int, float)) else 0,
                 "type": cat}
        if dist_km > 0.05:
            entry["pace_sec"] = int(round(dur_min * 60 / dist_km))
        runs.append(entry)
        STATE["runs"] = runs[-30:]
    save_state()


def check_garmin(manual=False):
    try:
        client = garmin_login()
        acts = client.get_activities(0, 5) or []
        processed = list(STATE.get("processed") or [])
        new_count = 0
        for act in reversed(acts):
            aid = str(act.get("activityId"))
            if aid in processed:
                continue
            process_activity(act, client)
            processed.append(aid)
            new_count += 1
            time.sleep(2)
        STATE["processed"] = processed[-300:]
        STATE["last_check"] = now().strftime("%Y-%m-%d %H:%M")
        save_state()
        if manual:
            send_telegram(f"✅ Проверка выполнена. Новых: {new_count}")
    except Exception as e:
        print("Garmin:", e)
        if manual:
            send_telegram("⚠️ Ошибка: " + str(e)[:300])


# ===================== ВОДА =====================
def get_water():
    w = STATE.get("water") or {}
    if w.get("date") != today():
        w = {"date": today(), "amount": 0, "target": BASE_WATER}
        STATE["water"] = w
        save_state()
    return w


def add_water(ml):
    w = get_water()
    w["amount"] = int(w.get("amount", 0)) + int(ml)
    STATE["water"] = w
    save_state()
    return w


def water_markup():
    return {"inline_keyboard": [
        [{"text": "💧 200 мл", "callback_data": "water_200"},
         {"text": "💧 400 мл", "callback_data": "water_400"}],
        [{"text": "💧 500 мл", "callback_data": "water_500"},
         {"text": "🚰 Свой объём", "callback_data": "water_custom"}]]}


# ===================== ПЛАНИРОВЩИК =====================
def mark(bucket, key, limit=60):
    items = list(STATE.get(bucket) or [])
    if key in items:
        return False
    items.append(key)
    STATE[bucket] = items[-limit:]
    save_state()
    return True


def scheduler():
    print("Планировщик запущен, часовой пояс:", TZ_NAME)
    while True:
        try:
            n = now()
            d = n.strftime("%Y-%m-%d")
            get_water()

            if n.hour in WATER_HOURS and n.minute < 2:
                if mark("water_sent", d + "-" + str(n.hour)):
                    w = get_water()
                    left = max(0, int(w["target"]) - int(w["amount"]))
                    send_telegram(f"💧 ВРЕМЯ ПИТЬ ВОДУ\n\nВыпито: {w['amount']} мл из {w['target']} мл\nОсталось: {left} мл",
                                  reply_markup=water_markup())

            if n.hour == EVENING_HOUR and EVENING_MIN <= n.minute < EVENING_MIN + 3:
                if mark("eve_done", d):
                    send_tomorrow_reminder()

            if n.hour in GARMIN_HOURS and n.minute < 2:
                if mark("garmin_done", d + "-" + str(n.hour)):
                    check_garmin()

            if n.weekday() == 0 and n.hour == 7 and 10 <= n.minute < 15:
                if mark("plan_done", "w-" + week_key()):
                    race = check_race_mode()
                    if race == "taper":
                        plan = build_taper_week()
                    elif race == "recovery":
                        plan = build_recovery_week()
                    else:
                        plan = build_week_plan()
                    if plan:
                        STATE["plan_week"] = plan
                        save_state()
                        send_telegram(f"📅 План на неделю готов!\n\n{render_week(plan)}")
        except Exception as e:
            print("Планировщик:", e)
        time.sleep(30)


def send_tomorrow_reminder():
    plan = STATE.get("plan_week") or {}
    days = plan.get("days") or []
    if len(days) < 7:
        return
    idx = (now().weekday() + 1) % 7
    d = days[idx]
    emoji = WORKOUT_TYPES.get(d["type"], {}).get("emoji", "🏃")
    txt = f"🌙 ЗАВТРА ({DAY_FULL.get(d['day'], d['day'])})\n\n"
    txt += f"{emoji} {d['type']}"
    if d["type"] != "Отдых":
        txt += f" · {dur_text(d['duration'])}"
        if d.get("hr"):
            txt += f" · ❤️ {d['hr']}"
        if d.get("pace"):
            txt += f" · ⚡ {d['pace']}"
    txt += "\n\n"
    if d.get("details"):
        txt += d["details"] + "\n\n"

    # Inline-кнопки
    markup = {"inline_keyboard": [
        [{"text": "✅ Сделаю", "callback_data": "confirm_tomorrow"},
         {"text": "⏸ Пропустить", "callback_data": "skip_tomorrow"},
         {"text": "🔄 Перенести", "callback_data": "move_tomorrow"}]]}
    send_telegram(txt, reply_markup=markup)


# ===================== ОБРАБОТКА ЕСТЕСТВЕННОГО ЯЗЫКА =====================
def handle_natural_language(text):
    """Обрабатывает сообщения естественным языком"""
    text_lower = text.lower()

    # Пропуск тренировки
    skip_words = ["пропускаю", "отмена", "не буду", "болею", "отдыхаю", "отменить", "устал"]
    if any(word in text_lower for word in skip_words):
        plan = STATE.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана на неделю ещё нет.")
            return
        today_idx = now().weekday()
        if today_idx < len(days):
            old_type = days[today_idx]["type"]
            days[today_idx] = {"day": DAY_NAMES[today_idx], "type": "Отдых", "duration": 0,
                               "hr": "", "pace": "", "details": "Отдых по запросу."}
            STATE["plan_week"] = plan
            save_state()
            send_telegram(f"✅ Сегодня ({DAY_NAMES[today_idx]}) — отдых (было: {old_type})")
        return

    # Перенос длительной
    if "длительн" in text_lower and ("суббот" in text_lower or "сб" in text_lower):
        plan = STATE.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана нет.")
            return
        # ПТ → отдых, СБ → длительная, ВС → отдых
        days[4] = {"day": "ПТ", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Отдых перед длительной."}
        long_run = days[6].copy()
        days[5] = long_run
        days[5]["day"] = "СБ"
        days[6] = {"day": "ВС", "type": "Отдых", "duration": 0, "hr": "", "pace": "", "details": "Восстановление после длительной."}
        STATE["plan_week"] = plan
        save_state()
        send_telegram("✅ Длительная перенесена на субботу. Воскресенье — отдых.\n\n" + render_week(plan))
        return

    # Добавление тренировки
    add_words = ["добавь", "добавить", "хочу"]
    workout_types = ["легкий бег", "лёгкий бег", "кардио", "силовую", "силовая"]
    if any(word in text_lower for word in add_words) and any(w in text_lower for w in workout_types):
        plan = STATE.get("plan_week") or {}
        days = plan.get("days") or []
        if len(days) < 7:
            send_telegram("Плана нет.")
            return
        today_idx = now().weekday()
        if today_idx < len(days) and days[today_idx]["type"] != "Отдых":
            send_telegram(f"⚠️ Сегодня уже есть тренировка: {days[today_idx]['type']}. Точно хочешь добавить ещё одну? Напиши 'да, добавь'.")
            STATE["vars"] = {"confirm_add": True}
            save_state()
            return
        # Определяем тип
        if "кардио" in text_lower:
            wtype = "Кардио"
        elif "силов" in text_lower:
            wtype = "Силовая верх+кор"
        else:
            wtype = "Бег легко"
        b = get_baselines()
        hr = get_hr_for_type(b, wtype)
        days[today_idx] = {"day": DAY_NAMES[today_idx], "type": wtype, "duration": 40,
                           "hr": f"{hr[0]}-{hr[1]}" if hr else "", "pace": "", "details": "Добавлено по запросу."}
        STATE["plan_week"] = plan
        save_state()
        send_telegram(f"✅ Добавлено: {wtype}\n\n" + render_week(plan))
        return


# ===================== КОМАНДЫ =====================
HELP = ("🤖 ПЕРСОНАЛЬНЫЙ ИИ-ТРЕНЕР\n\n"
        "🏃 Анализирует тренировки из Garmin\n"
        "📊 Считает темпы и пульс по твоим данным (регрессия)\n"
        "📅 Строит планы с фиксированной структурой недели\n"
        "🔄 Чередуёт качественную работу (интервалы/темповая/горки)\n"
        "💧 Напоминает пить воду\n"
        "🏁 Режим соревнований с подводкой\n\n"
        "📅 /week — план на неделю\n"
        "📆 /month — план на месяц\n"
        "🌙 /tomorrow — что завтра\n"
        "🔄 /newweek — пересобрать неделю\n"
        "↩️ /undo_plan — вернуть план\n\n"
        "💧 /water — вода сегодня\n\n"
        "🎯 /set_goal <текст> — цель\n"
        "🎯 /my_goal — моя цель\n\n"
        "📥 /import_history — импорт 30 тренировок\n"
        "🏁 /race <дата> <дистанция> — режим соревнований\n\n"
        "🩺 /health — восстановление\n"
        "🔍 /check — проверить Garmin\n"
        "⚙️ /status — диагностика\n\n"
        "Можно писать просто текстом: 'пропускаю', 'перенеси длительную на субботу', 'добавь кардио'")


def handle_update(update):
    if "callback_query" in update:
        cb = update["callback_query"]
        tg_api("answerCallbackQuery", {"callback_query_id": cb["id"]})
        msg = cb.get("message") or {}
        data = cb.get("data", "")

        if data == "water_custom":
            STATE["vars"] = {"waiting_water": True}
            save_state()
            send_telegram("Напиши число — сколько мл выпил.")
        elif data.startswith("water_"):
            try:
                amount = int(data.split("_")[1])
            except:
                return
            w = add_water(amount)
            left = max(0, int(w["target"]) - int(w["amount"]))
            edit_telegram(msg["chat"]["id"], msg["message_id"],
                          f"✅ Записано {amount} мл\nОсталось: {left} мл")
        elif data == "confirm_tomorrow":
            edit_telegram(msg["chat"]["id"], msg["message_id"], "✅ Отлично! Увидимся на тренировке.")
        elif data == "skip_tomorrow":
            plan = STATE.get("plan_week") or {}
            days = plan.get("days") or []
            idx = (now().weekday() + 1) % 7
            if idx < len(days):
                days[idx] = {"day": DAY_NAMES[idx], "type": "Отдых", "duration": 0,
                             "hr": "", "pace": "", "details": "Пропущено по кнопке."}
                STATE["plan_week"] = plan
                save_state()
                edit_telegram(msg["chat"]["id"], msg["message_id"], "⏸ Завтра — отдых.")
        elif data == "move_tomorrow":
            edit_telegram(msg["chat"]["id"], msg["message_id"],
                          "🔄 Напиши, куда перенести: 'перенеси на пятницу' или 'перенеси длительную на субботу'")
        return

    msg = update.get("message") or {}
    text = (msg.get("text") or "").strip()
    if not text:
        return
    if str((msg.get("chat") or {}).get("id", "")) != TELEGRAM_CHAT_ID:
        return

    # Подтверждение добавления
    if (STATE.get("vars") or {}).get("confirm_add") and text.lower() in ["да", "да добавь", "добавь"]:
        STATE["vars"] = {}
        save_state()
        plan = STATE.get("plan_week") or {}
        days = plan.get("days") or []
        today_idx = now().weekday()
        if today_idx < len(days):
            days[today_idx] = {"day": DAY_NAMES[today_idx], "type": "Кардио", "duration": 30,
                               "hr": "120-135", "pace": "", "details": "Добавлено по запросу."}
            STATE["plan_week"] = plan
            save_state()
            send_telegram("✅ Добавлено: Кардио 30 мин\n\n" + render_week(plan))
        return

    # Ожидание воды
    if (STATE.get("vars") or {}).get("waiting_water"):
        STATE["vars"] = {}
        save_state()
        if text.isdigit():
            w = add_water(int(text))
            send_telegram(f"✅ Записано {text} мл\nВсего: {w['amount']} из {w['target']} мл")
        else:
            send_telegram("Это не число.")
        return

    # Команды
    if text.startswith("/set_goal"):
        goal = text[len("/set_goal"):].strip()
        if goal:
            STATE["profile"]["goal"] = goal
            save_state()
            send_telegram("✅ Цель сохранена: " + goal)
        else:
            send_telegram("Напиши так: /set_goal пробежать полумарафон за 2 часа")
    elif text == "/my_goal":
        send_telegram("🎯 Цель: " + ((STATE.get("profile") or {}).get("goal") or "не задана"))
    elif text == "/water":
        w = get_water()
        left = max(0, int(w["target"]) - int(w["amount"]))
        send_telegram(f"💧 ВОДА СЕГОДНЯ\n\nВыпито: {w['amount']} мл\nНорма: {w['target']} мл\nОсталось: {left} мл",
                      reply_markup=water_markup())
    elif text == "/week":
        send_telegram(render_week(STATE.get("plan_week")))
    elif text in ("/month", "/plan"):
        send_telegram("📆 План на месяц генерируется автоматически 1-го числа. Используй /week для текущего плана.")
    elif text == "/tomorrow":
        send_tomorrow_reminder()
    elif text == "/newweek":
        send_telegram("⏳ Пересобираю неделю...")
        race = check_race_mode()
        if race == "taper":
            plan = build_taper_week()
        elif race == "recovery":
            plan = build_recovery_week()
        else:
            plan = build_week_plan()
        if plan:
            STATE["plan_week"] = plan
            save_state()
            send_telegram(render_week(plan))
    elif text == "/undo_plan":
        send_telegram("↩️ Функция в разработке. Напиши /newweek для пересборки.")
    elif text == "/import_history":
        send_telegram("⏳ Импортирую 30 тренировок...")
        threading.Thread(target=import_history, kwargs={"count": 30}, daemon=True).start()
    elif text.startswith("/race"):
        parts = text[len("/race"):].strip().split()
        if len(parts) >= 2:
            set_race_mode(parts[0], " ".join(parts[1:]))
        else:
            send_telegram("Формат: /race <дата> <дистанция>\nПример: /race 15.10.2026 10км")
    elif text == "/health":
        rec = STATE.get("recovery") or {}
        txt = "🩺 ВОССТАНОВЛЕНИЕ\n\n"
        if rec.get("sleep_h"):
            txt += f"😴 Сон: {rec['sleep_h']} ч\n"
        if rec.get("hrv"):
            txt += f"📉 HRV: {rec['hrv']} мс"
            if rec.get("hrv_base"):
                txt += f" (норма {rec['hrv_base']})"
            txt += "\n"
        if rec.get("rhr"):
            txt += f"❤️ Пульс покоя: {rec['rhr']}"
            if rec.get("rhr_base"):
                txt += f" (обычно {rec['rhr_base']})"
            txt += "\n"
        if not rec:
            txt += "Нет данных. Сделай тренировку — бот обновит."
        send_telegram(txt)
    elif text == "/check":
        send_telegram("⏳ Проверяю Garmin...")
        threading.Thread(target=check_garmin, kwargs={"manual": True}, daemon=True).start()
    elif text == "/status":
        w = get_water()
        b = get_baselines()
        runs = STATE.get("runs") or []
        txt = "⚙️ ДИАГНОСТИКА\n\n"
        txt += f"🕒 Время: {now().strftime('%Y-%m-%d %H:%M')} ({TZ_NAME})\n"
        txt += f"💧 Вода: {w['amount']}/{w['target']} мл\n"
        txt += f"🏃 Тренировок: {len(runs)}\n"
        txt += f"📊 {b['method']}\n"
        if b.get("easy"):
            txt += f"⚡ Лёгкий: {sec_to_pace(b['easy'])} /км\n"
        if b.get("tempo"):
            txt += f"⚡ Темповый: {sec_to_pace(b['tempo'])} /км\n"
        if b.get("interval"):
            txt += f"⚡ Интервалы: {sec_to_pace(b['interval'])} /км\n"
        if b.get("hr_max"):
            txt += f"❤️ Макс. пульс: {b['hr_max']}\n"
        if STATE.get("race_date"):
            txt += f"🏁 Соревнование: {STATE['race_date']}\n"
        txt += f"💾 Хранилище: {'GitHub Gist' if use_gist() else 'локальный файл'}\n"
        send_telegram(txt)
    elif text in ("/help", "/start"):
        send_telegram(HELP)
    elif text.startswith("/"):
        send_telegram("Не знаю такую команду. Список: /help")
    else:
        handle_natural_language(text)


def telegram_listener():
    print("Слушатель Telegram запущен")
    url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/getUpdates"
    offset = int(STATE.get("tg_offset") or 0)
    if offset == 0:
        try:
            ups = requests.get(url, params={"timeout": 0}, timeout=30).json().get("result", [])
            if ups:
                offset = ups[-1]["update_id"] + 1
                STATE["tg_offset"] = offset
                save_state()
        except Exception as e:
            print("Стартовые апдейты:", e)
    while True:
        try:
            data = requests.get(url, params={"offset": offset, "timeout": 30}, timeout=45).json()
            if not data.get("ok"):
                print("getUpdates:", str(data)[:200])
                time.sleep(5)
                continue
            for up in data.get("result", []):
                offset = up["update_id"] + 1
                try:
                    handle_update(up)
                except Exception as e:
                    print("Обработка апдейта:", e)
                STATE["tg_offset"] = offset
                save_state()
        except Exception as e:
            print("Слушатель:", e)
            time.sleep(5)


# ===================== FLASK =====================
app = Flask(__name__)


@app.route("/")
@app.route("/health")
def health():
    return "OK", 200


if __name__ == "__main__":
    load_state()
    set_menu()
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=telegram_listener, daemon=True).start()
    print("Веб-сервер на порту", PORT)
    app.run(host="0.0.0.0", port=PORT)
