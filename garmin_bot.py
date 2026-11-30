import os
import re
import json
import time
import uuid
import glob
import math
import threading
import tempfile
from datetime import datetime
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
MIN_RUN_MIN = 40
MIN_LONG_MIN = 60
DAY_NAMES = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
DAY_FULL = {"ПН": "понедельник", "ВТ": "вторник", "СР": "среда", "ЧТ": "четверг",
            "ПТ": "пятница", "СБ": "суббота", "ВС": "воскресенье"}
RUN_TYPES = ["Бег легко", "Длительный", "Темповый", "Интервалы"]
TYPE_EMOJI = {"Отдых": "🛌", "Бег легко": "🟢", "Длительный": "🏃", "Темповый": "🟠",
              "Интервалы": "🔴", "Силовая": "💪", "Кардио": "🚴"}
STRENGTH_DEFAULT = ("Присед 3×10, выпады 3×10 на ногу, ягодичный мост 3×12, "
                    "тяга резинки 3×12, планка 3×40 сек. Отдых между подходами 60-90 сек.")
CARDIO_DEFAULT = "Велотренажёр или эллипс, ровно, можешь спокойно говорить."

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_STATE = os.path.join(BASE_DIR, "state.json")
TOKEN_DIR = os.path.join(tempfile.gettempdir(), "garmin_tokens")
GIST_URL = "https://api.github.com/gists/" + GIST_ID
LOCK = threading.Lock()

DEFAULT_STATE = {
    "processed": [], "runs": [], "rhr_hist": [],
    "water": {"date": "", "amount": 0, "target": BASE_WATER},
    "profile": {"goal": ""},
    "plan_month": {}, "plan_week": {}, "plan_backup": {}, "recovery": {}, "vars": {},
    "water_sent": [], "garmin_done": [], "morning_done": [], "plan_done": [], "eve_done": [],
    "tg_offset": 0, "garmin_tokens": {},
    "last_adjust": "", "last_check": "", "last_error": "",
    "pace_method": "", "pace_r2": 0,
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
    ("start", "Запуск и список команд"),
    ("help", "Все команды"),
    ("week", "План на неделю подробно"),
    ("month", "План на месяц подробно"),
    ("tomorrow", "Что завтра по плану"),
    ("newweek", "Пересобрать неделю"),
    ("newmonth", "Пересобрать месяц"),
    ("undo_plan", "Вернуть прежний план"),
    ("water", "Вода сегодня"),
    ("set_goal", "Задать цель"),
    ("my_goal", "Моя цель"),
    ("import_history", "Импорт 30 тренировок из Garmin"),
]


def set_menu():
    tg_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in MENU]})


# ===================== GIGACHAT =====================
_giga = {"token": None, "exp": 0}

SYSTEM = ("Ты опытный беговой тренер и спортивный физиолог. Отвечай на русском языке. "
          "НЕ используй markdown (звёздочки, решётки, таблицы). "
          "Каждый раздел начинай с эмодзи и заголовка ЗАГЛАВНЫМИ. Пункты начинай с символа •. "
          "Пиши коротко и по делу, живым языком, обращайся на 'ты'. "
          "Используй ТОЛЬКО переданные цифры, ничего не выдумывай и не пересчитывай.")

JSON_SYSTEM = ("Ты опытный беговой тренер. Отвечай ТОЛЬКО валидным JSON без пояснений, "
               "без markdown и без обратных кавычек. Все строки на русском языке.")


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
        return "❌ Нет связи с GigaChat (не удалось получить токен)."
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


# ===================== РАСЧЁТ ТЕМПОВ ЧЕРЕЗ РЕГРЕССИЮ ПУЛЬС-ТЕМП =====================
def linear_regression(xs, ys):
    """Возвращает (slope, intercept, r2)"""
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
    """Рассчитывает темпы через регрессию пульс-темпа или fallback на Карвонена"""
    runs = STATE.get("runs") or []
    # Только беговые тренировки с пульсом и темпом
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

    result = {"easy": 0, "tempo": 0, "interval": 0, "long": 0,
              "hr_max": hr_max, "hr_rest": hr_rest, "count": len(runs),
              "method": "нет данных", "r2": 0,
              "easy_hr": (0, 0), "tempo_hr": (0, 0), "interval_hr": (0, 0), "long_hr": (0, 0)}

    if len(data) < 3:
        result["method"] = f"мало данных ({len(data)} точек, нужно ≥3)"
        return result

    # Сортируем по пульсу и берём медианные темпы в окнах ±8 ударов
    data.sort()
    hr_values = [d[0] for d in data]
    pace_values = [d[1] for d in data]

    # Проверяем разброс пульса — нужен минимум 15 уд/мин разницы
    hr_range = max(hr_values) - min(hr_values)
    if hr_range < 15:
        #Fallback: все тренировки примерно одинаковые — используем медиану и Карвонена
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        median_hr = sorted(hr_values)[len(hr_values) // 2]
        if hr_max and hr_rest and hr_max > hr_rest:
            def k(f):
                return int(round((hr_rest + f * (hr_max - hr_rest)) / 5.0) * 5)
            easy_hr = (k(0.65), k(0.75))
            tempo_hr = (k(0.85), k(0.90))
            interval_hr = (k(0.92), k(0.95))
            long_hr = (k(0.65), k(0.72))
        else:
            easy_hr = (median_hr - 10, median_hr + 5)
            tempo_hr = (median_hr + 15, median_hr + 25)
            interval_hr = (median_hr + 25, median_hr + 35)
            long_hr = (median_hr - 10, median_hr)

        result.update({
            "easy": median_pace,
            "tempo": median_pace - 20,
            "interval": median_pace - 35,
            "long": median_pace + 15,
            "method": "Карвонен (малый разброс пульса)",
            "r2": 0,
            "easy_hr": easy_hr, "tempo_hr": tempo_hr,
            "interval_hr": interval_hr, "long_hr": long_hr,
        })
        return result

    # Основная ветка: линейная регрессия пульс → темп
    slope, intercept, r2 = linear_regression(hr_values, pace_values)
    if slope is None or r2 < 0.3:
        # Регрессия ненадёжна — fallback
        median_pace = sorted(pace_values)[len(pace_values) // 2]
        result.update({
            "easy": median_pace,
            "tempo": median_pace - 20,
            "interval": median_pace - 35,
            "long": median_pace + 15,
            "method": "медиана (регрессия ненадёжна)",
            "r2": r2,
        })
        return result

    def pace_at_hr(hr):
        return int(round(slope * hr + intercept))

    # Целевые пульсы по Карвонену
    if hr_max and hr_rest and hr_max > hr_rest:
        def k(f):
            return int(round((hr_rest + f * (hr_max - hr_rest)) / 5.0) * 5)
        easy_hr = (k(0.65), k(0.75))
        tempo_hr = (k(0.85), k(0.90))
        interval_hr = (k(0.92), k(0.95))
        long_hr = (k(0.65), k(0.72))
    else:
        median_hr = sorted(hr_values)[len(hr_values) // 2]
        easy_hr = (median_hr - 10, median_hr + 5)
        tempo_hr = (median_hr + 15, median_hr + 25)
        interval_hr = (median_hr + 25, median_hr + 35)
        long_hr = (median_hr - 10, median_hr)

    easy_pace = pace_at_hr((easy_hr[0] + easy_hr[1]) // 2)
    tempo_pace = pace_at_hr((tempo_hr[0] + tempo_hr[1]) // 2)
    interval_pace = pace_at_hr((interval_hr[0] + interval_hr[1]) // 2)
    long_pace = pace_at_hr((long_hr[0] + long_hr[1]) // 2)

    # Защита от аномалий: темповый не может быть быстрее интервалов
    if tempo_pace < interval_pace:
        tempo_pace = interval_pace
    # Лёгкий не может быть быстрее темпового
    if easy_pace < tempo_pace:
        easy_pace = tempo_pace + 10
    # Длительный не может быть быстрее лёгкого
    if long_pace < easy_pace:
        long_pace = easy_pace + 10

    result.update({
        "easy": easy_pace,
        "tempo": tempo_pace,
        "interval": interval_pace,
        "long": long_pace,
        "method": f"регрессия пульс-темпа (R²={r2:.2f})",
        "r2": r2,
        "easy_hr": easy_hr, "tempo_hr": tempo_hr,
        "interval_hr": interval_hr, "long_hr": long_hr,
    })
    return result


def pace_ranges_from_baselines(b):
    """Возвращает диапазоны темпов для каждого типа тренировки"""
    if not b.get("easy"):
        return {}
    return {
        "Бег легко": (b["easy"], b["easy"] + 20),
        "Длительный": (b["long"], b["long"] + 25),
        "Темповый": (b["tempo"] - 10, b["tempo"] + 10),
        "Интервалы": (b["interval"] - 10, b["interval"] + 10),
    }


def hr_ranges_from_baselines(b):
    if not b.get("hr_max"):
        return {}
    return {
        "Бег легко": b.get("easy_hr", (0, 0)),
        "Длительный": b.get("long_hr", (0, 0)),
        "Темповый": b.get("tempo_hr", (0, 0)),
        "Интервалы": b.get("interval_hr", (0, 0)),
    }


def baseline_text():
    b = get_baselines()
    if b["count"] < 3:
        return f"мало данных ({b['count']} тренировок, нужно минимум 3)"
    parts = [b["method"]]
    if b.get("easy"):
        parts.append("лёгкий " + sec_to_pace(b["easy"]) + " /км")
    if b.get("tempo"):
        parts.append("темповый " + sec_to_pace(b["tempo"]) + " /км")
    if b.get("interval"):
        parts.append("интервалы " + sec_to_pace(b["interval"]) + " /км")
    if b.get("long"):
        parts.append("длительный " + sec_to_pace(b["long"]) + " /км")
    if b.get("hr_max"):
        parts.append("макс. пульс " + str(b["hr_max"]))
    return "; ".join(parts)


def recent_summary():
    runs = STATE.get("runs") or []
    if not runs:
        return "нет данных"
    out = []
    for r in runs[-5:]:
        out.append(str(r.get("date")) + ": " + str(r.get("dist")) + " км за " +
                   mmss((r.get("dur") or 0) * 60) + ", ср. пульс " + str(r.get("hr")))
    return "; ".join(out)


def recovery_text(rec=None):
    rec = rec if rec is not None else (STATE.get("recovery") or {})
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


# ===================== ПРАВИЛА ТРЕНЕРА =====================
RULES = """Жёсткие правила, нарушать нельзя:
1. Минимум одна силовая тренировка в неделю (45 мин, упражнения перечисли).
2. Темповая и интервалы НЕ могут быть на одной неделе. Максимум одна качественная беговая работа в неделю.
3. Длительная пробежка ТОЛЬКО в воскресенье.
4. Любая пробежка минимум 40 минут, длительная минимум 60 минут.
5. НЕ указывай поля hr и pace в JSON — код подставит их автоматически из реальных данных спортсмена.
6. Интервалы опиши полностью: разминка сколько минут, сколько повторов × сколько минут быстро, сколько минут отдых и чем (трусца/шаг), заминка сколько минут.
7. Силовая и кардио всегда с длительностью в минутах.
8. Рост недельного объёма не больше 10-15 процентов, каждая 4-я неделя разгрузочная."""


def norm_type(t):
    t = str(t or "").lower()
    if "интервал" in t:
        return "Интервалы"
    if "темп" in t:
        return "Темповый"
    if "длит" in t or "long" in t:
        return "Длительный"
    if "сил" in t or "strength" in t:
        return "Силовая"
    if "кардио" in t or "вел" in t or "эллипс" in t or "плав" in t or "cardio" in t:
        return "Кардио"
    if "отдых" in t or "rest" in t or t.strip() == "":
        return "Отдых"
    return "Бег легко"


def volume_minutes(volume, easy):
    v = str(volume or "")
    nums = re.findall(r"\d+", v)
    if not nums:
        return 0
    n = int(nums[0])
    if "км" in v and easy:
        return int(round(n * easy / 60.0))
    return n


def interval_details(minutes):
    reps = max(4, min(8, (minutes - 25) // 5))
    return ("Разминка 15 мин; " + str(reps) + "×3 мин быстро, отдых 2 мин лёгкой трусцой; "
            "заминка 10 мин")


def enforce_week(plan):
    b = get_baselines()
    if b["count"] < 3:
        return None
    pr = pace_ranges_from_baselines(b)
    hr = hr_ranges_from_baselines(b)
    raw_days = plan.get("days") if isinstance(plan.get("days"), list) else []
    days = []
    for i in range(7):
        d = raw_days[i] if i < len(raw_days) and isinstance(raw_days[i], dict) else {}
        days.append({
            "day": DAY_NAMES[i],
            "type": norm_type(d.get("type")),
            "volume": str(d.get("volume") or "").strip(),
            "hr": "",
            "pace": "",
            "details": str(d.get("details") or "").strip(),
        })

    types = [d["type"] for d in days]
    if "Силовая" not in types:
        idx = None
        for i, d in enumerate(days):
            if d["type"] == "Кардио" and i != 6:
                idx = i
                break
        if idx is None:
            run_idx = [i for i, d in enumerate(days) if d["type"] == "Бег легко" and i != 6]
            if len(run_idx) >= 2:
                idx = run_idx[0]
        if idx is None:
            idx = 2
        days[idx] = {"day": DAY_NAMES[idx], "type": "Силовая", "volume": "45 мин",
                     "hr": "", "pace": "", "details": STRENGTH_DEFAULT}

    if "Темповый" in types and "Интервалы" in types:
        keep = "Интервалы" if "интервал" in str(plan.get("focus", "")).lower() else "Темповый"
        for d in days:
            if d["type"] in ("Темповый", "Интервалы") and d["type"] != keep:
                d["type"] = "Бег легко"
                d["volume"] = "45 мин"
                d["details"] = "Ровно, разговорный темп, без ускорений."

    long_idx = [i for i, d in enumerate(days) if d["type"] == "Длительный"]
    if long_idx and long_idx[0] != 6:
        i = long_idx[0]
        days[i], days[6] = days[6], days[i]
        days[i]["day"] = DAY_NAMES[i]
        days[6]["day"] = DAY_NAMES[6]
    if not long_idx:
        days[6] = {"day": "ВС", "type": "Длительный", "volume": "70 мин", "hr": "", "pace": "",
                   "details": "Ровно в лёгком темпе, последние 10 мин можно чуть быстрее."}

    for d in days:
        t = d["type"]
        if t in RUN_TYPES:
            mins = volume_minutes(d["volume"], b["easy"])
            minimum = MIN_LONG_MIN if t == "Длительный" else MIN_RUN_MIN
            if mins < minimum:
                mins = minimum
            d["volume"] = str(mins) + " мин"
            if t in pr:
                d["pace"] = sec_to_pace(pr[t][0]) + "-" + sec_to_pace(pr[t][1])
            if t in hr and hr[t][0] > 0:
                d["hr"] = str(hr[t][0]) + "-" + str(hr[t][1])
            if t == "Интервалы" and not re.search(r"\d+\s*[×xх]", d["details"]):
                d["details"] = interval_details(mins)
            if t == "Темповый" and not d["details"]:
                d["details"] = "Разминка 15 мин, затем 20-25 мин в темповом темпе, заминка 10 мин."
            if t in ("Бег легко", "Длительный") and not d["details"]:
                d["details"] = "Ровно, разговорный темп, можешь говорить фразами."
        elif t == "Силовая":
            if not d["volume"]:
                d["volume"] = "45 мин"
            if not d["details"]:
                d["details"] = STRENGTH_DEFAULT
        elif t == "Кардио":
            if not d["volume"]:
                d["volume"] = "40 мин"
            if not d["details"]:
                d["details"] = CARDIO_DEFAULT
        else:
            d["volume"] = ""
            d["hr"] = ""
            d["pace"] = ""
            if not d["details"]:
                d["details"] = "Полный отдых или спокойная прогулка 30-40 мин."

    plan["days"] = days
    plan["focus"] = str(plan.get("focus") or "").strip()
    plan["note"] = str(plan.get("note") or "").strip()
    return plan


def enforce_month(plan):
    b = get_baselines()
    if b["count"] < 3:
        return None
    pr = pace_ranges_from_baselines(b)
    raw_weeks = plan.get("weeks") if isinstance(plan.get("weeks"), list) else []
    weeks = []
    for i in range(4):
        w = raw_weeks[i] if i < len(raw_weeks) and isinstance(raw_weeks[i], dict) else {}
        focus = str(w.get("focus") or "").strip()
        runs = str(w.get("runs") or "").strip()
        strength = str(w.get("strength") or "").strip()
        cardio = str(w.get("cardio") or "").strip()
        key = str(w.get("key") or "").strip()
        if runs and "км" not in runs:
            nums = re.findall(r"\d+", runs)
            runs = (nums[0] + " км/нед") if nums else "3 пробежки, 20 км/нед"
        if not runs:
            runs = "3 пробежки, 20 км/нед"
        if not re.search(r"[1-9]", strength):
            strength = "1×45 мин"
        if "мин" not in strength:
            strength += " мин"
        if not re.search(r"[1-9]", cardio):
            cardio = "1×40 мин"
        if "мин" not in cardio:
            cardio += " мин"
        if not key:
            pace = ""
            if "Длительный" in pr:
                pace = " в " + sec_to_pace(pr["Длительный"][0]) + "-" + sec_to_pace(pr["Длительный"][1]) + " /км"
            key = "Вс — длительный " + str(60 + 5 * i) + " мин" + pace
        else:
            key = re.sub(r"\d{1,2}[:.]\d{2}\s*[-–]\s*\d{1,2}[:.]\d{2}", "", key)
            key = re.sub(r"\s+/км\s*", " /км", key).strip()
            if "Длительный" in pr and "в лёгком" in key:
                key = key.replace("в лёгком темпе",
                                  "в " + sec_to_pace(pr["Длительный"][0]) + "-" + sec_to_pace(pr["Длительный"][1]) + " /км")
        if i == 3 and "разгруз" not in focus.lower():
            focus = "Разгрузка и восстановление"
        if not focus:
            focus = ["База", "Развитие", "Пик", "Разгрузка"][i]
        weeks.append({"n": i + 1, "focus": focus, "runs": runs,
                      "strength": strength, "cardio": cardio, "key": key})
    plan["weeks"] = weeks
    plan["focus"] = str(plan.get("focus") or "").strip()
    plan["note"] = str(plan.get("note") or "").strip()
    return plan


# ===================== РЕНДЕР ПЛАНОВ =====================
def day_card(d):
    emoji = TYPE_EMOJI.get(d["type"], "🏃")
    head = emoji + " " + d["day"] + " — " + d["type"]
    if d.get("volume") and d["type"] != "Отдых":
        head += " · " + d["volume"]
    lines = [head]
    meta = []
    if d.get("hr"):
        s = "❤️ " + d["hr"] + " уд/мин"
        if d["type"] == "Интервалы":
            s += " в быстрых отрезках"
        meta.append(s)
    if d.get("pace"):
        meta.append("⚡ " + d["pace"] + " /км")
    if meta:
        lines.append("   " + " · ".join(meta))
    if d.get("details"):
        lines.append("   " + d["details"])
    return "\n".join(lines)


def render_week(plan, title=None):
    if not plan:
        return "📅 План на неделю ещё не готов. Напиши /newweek"
    if not plan.get("days"):
        return plan.get("raw") or "📅 План пуст. Напиши /newweek"
    txt = (title or ("📅 НЕДЕЛЯ " + str(plan.get("week", "")))) + "\n"
    if plan.get("focus"):
        txt += "🎯 Фокус: " + plan["focus"] + "\n"
    txt += "\n"
    txt += "\n\n".join(day_card(d) for d in plan["days"])
    if plan.get("note"):
        txt += "\n\n💡 " + plan["note"]
    return txt


def render_month(plan):
    if not plan:
        return "📆 План на месяц ещё не готов. Напиши /newmonth"
    if not plan.get("weeks"):
        return plan.get("raw") or "📆 План пуст. Напиши /newmonth"
    nums = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    txt = "📆 МЕСЯЦ " + str(plan.get("month", "")) + "\n"
    if plan.get("focus"):
        txt += "🎯 Цель месяца: " + plan["focus"] + "\n"
    for w in plan["weeks"]:
        txt += "\n" + nums[w["n"] - 1] + " НЕДЕЛЯ " + str(w["n"]) + " — " + w["focus"] + "\n"
        txt += "   🏃 Бег: " + w["runs"] + "\n"
        txt += "   💪 Силовые: " + w["strength"] + "\n"
        txt += "   🚴 Кардио: " + w["cardio"] + "\n"
        txt += "   🔑 Ключевая: " + w["key"] + "\n"
    if plan.get("note"):
        txt += "\n💡 " + plan["note"]
    return txt


WEEK_PROMPT = """Составь план тренировок на неделю {week}.
Цель: {goal}.
Фокус месяца: {mfocus}.
Последние тренировки: {recent}.
Восстановление: {rec}.
Рабочие темпы и пульс: {baselines}.
Причина корректировки: {reason}.

{rules}

Верни ТОЛЬКО JSON такой структуры:
{{"focus": "фокус недели одним предложением",
 "days": [
  {{"day": "ПН", "type": "Отдых", "volume": "", "details": "прогулка 30 мин"}},
  {{"day": "ВТ", "type": "Бег легко", "volume": "50 мин", "details": "ровно, разговорный темп"}},
  {{"day": "СР", "type": "Силовая", "volume": "45 мин", "details": "упражнения с подходами"}},
  {{"day": "ЧТ", "type": "Бег легко", "volume": "45 мин", "details": "ровно"}},
  {{"day": "ПТ", "type": "Отдых", "volume": "", "details": ""}},
  {{"day": "СБ", "type": "Кардио", "volume": "40 мин", "details": "велотренажёр"}},
  {{"day": "ВС", "type": "Длительный", "volume": "70 мин", "details": "ровно в лёгком темпе"}}
 ],
 "note": "заметка одним предложением"}}
Ровно 7 дней в порядке ПН..ВС. Типы только: Отдых, Бег легко, Длительный, Темповый, Интервалы, Силовая, Кардио.
НЕ указывай поля hr и pace — код подставит их автоматически из реальных данных."""

MONTH_PROMPT = """Составь план тренировок на месяц {month}.
Цель: {goal}.
Последние тренировки: {recent}.
Восстановление: {rec}.
Рабочие темпы и пульс: {baselines}.
Причина корректировки: {reason}.

{rules}

Верни ТОЛЬКО JSON такой структуры:
{{"focus": "цель месяца одним предложением",
 "weeks": [
  {{"n": 1, "focus": "База и техника", "runs": "3 пробежки, 22 км (около 2 ч 40 мин)", "strength": "2×45 мин", "cardio": "1×40 мин", "key": "Вс — длительный 70 мин"}},
  {{"n": 2, "focus": "Развитие аэробной базы", "runs": "3 пробежки, 25 км (около 3 ч)", "strength": "2×45 мин", "cardio": "1×40 мин", "key": "Вс — длительный 80 мин"}},
  {{"n": 3, "focus": "Пиковая нагрузка", "runs": "3 пробежки, 28 км (около 3 ч 20 мин)", "strength": "2×45 мин", "cardio": "1×40 мин", "key": "ЧТ — темповый 50 мин: разминка 15 мин, 25 мин в темповом темпе, заминка 10 мин"}},
  {{"n": 4, "focus": "Разгрузка и восстановление", "runs": "3 пробежки, 16 км (около 2 ч)", "strength": "1×40 мин", "cardio": "1×30 мин", "key": "Вс — длительный 60 мин легко"}}
 ],
 "note": "заметка одним предложением"}}
Ровно 4 недели. В runs всегда указывай и число пробежек, и километры за неделю, и примерное время.
В strength и cardio всегда число тренировок × минуты. В key — день, тип и минуты (без темпа)."""


def generate_week(reason="плановая неделя", notify=True):
    b = get_baselines()
    if b["count"] < 3:
        send_telegram(f"⚠️ Нужно минимум 3 тренировки для расчёта темпов. Сейчас их {b['count']}. Потренируйся ещё, потом попробуй /newweek.")
        return {}
    prof = STATE.get("profile") or {}
    prompt = WEEK_PROMPT.format(week=week_key(),
                                goal=prof.get("goal") or "общая форма",
                                mfocus=(STATE.get("plan_month") or {}).get("focus") or "не задан",
                                recent=recent_summary(), rec=recovery_text(),
                                baselines=baseline_text(), reason=reason, rules=RULES)
    data = extract_json(ask_gigachat(prompt, system=JSON_SYSTEM))
    if data is None:
        data = extract_json(ask_gigachat(prompt + "\n\nВерни ТОЛЬКО JSON.", system=JSON_SYSTEM))
    if data is None:
        if (STATE.get("plan_week") or {}).get("days"):
            send_telegram("⚠️ Не удалось пересобрать неделю, оставляю прежний план. Попробуй /newweek ещё раз.")
            return STATE["plan_week"]
        send_telegram("⚠️ GigaChat вернула план в свободной форме. Попробуй /newweek ещё раз.")
        return {}
    plan = enforce_week(data)
    if plan is None:
        send_telegram("⚠️ Недостаточно тренировок для расчёта темпов.")
        return {}
    plan["week"] = week_key()
    plan["reason"] = reason
    STATE["plan_week"] = plan
    save_state()
    if notify:
        send_telegram(render_week(plan))
    return plan


def generate_month(reason="начало месяца", notify=True):
    b = get_baselines()
    if b["count"] < 3:
        send_telegram(f"⚠️ Нужно минимум 3 тренировки для расчёта темпов. Сейчас их {b['count']}. Потренируйся ещё, потом попробуй /newmonth.")
        return {}
    prof = STATE.get("profile") or {}
    prompt = MONTH_PROMPT.format(month=now().strftime("%Y-%m"),
                                 goal=prof.get("goal") or "общая форма",
                                 recent=recent_summary(), rec=recovery_text(),
                                 baselines=baseline_text(), reason=reason, rules=RULES)
    data = extract_json(ask_gigachat(prompt, system=JSON_SYSTEM))
    if data is None:
        data = extract_json(ask_gigachat(prompt + "\n\nВерни ТОЛЬКО JSON.", system=JSON_SYSTEM))
    if data is None:
        if (STATE.get("plan_month") or {}).get("weeks"):
            send_telegram("⚠️ Не удалось пересобрать месяц, оставляю прежний план. Попробуй /newmonth ещё раз.")
            return STATE["plan_month"]
        send_telegram("⚠️ GigaChat вернула план в свободной форме. Попробуй /newmonth ещё раз.")
        return {}
    plan = enforce_month(data)
    if plan is None:
        send_telegram("⚠️ Недостаточно тренировок для расчёта темпов.")
        return {}
    plan["month"] = now().strftime("%Y-%m")
    plan["reason"] = reason
    STATE["plan_month"] = plan
    save_state()
    if notify:
        send_telegram(render_month(plan))
    return plan


# ===================== ИМПОРТ ИСТОРИИ =====================
def import_history(count=30):
    """Импортирует последние count тренировок из Garmin без спама в Telegram"""
    try:
        client = garmin_login()
        acts = client.get_activities(0, count) or []
        processed = set(STATE.get("processed") or [])
        runs = STATE.get("runs") or []
        imported = 0
        skipped = 0

        for act in reversed(acts):
            aid = str(act.get("activityId"))
            if aid in processed:
                skipped += 1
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
                    "eff": (dist_km * 1000.0 / dur_min) / hr if hr > 60 else 0,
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
               f"⏭ Пропущено (уже были): {skipped}\n"
               f"🏃 Беговых с пульсом: {len([r for r in runs if r.get('type') == 'Бег' and r.get('pace_sec')])}\n\n"
               f"📊 Метод расчёта: {b['method']}\n"
               f"⚡ Лёгкий темп: {sec_to_pace(b['easy']) if b['easy'] else 'н/д'} /км\n"
               f"⚡ Темповый: {sec_to_pace(b['tempo']) if b.get('tempo') else 'н/д'} /км\n"
               f"⚡ Интервалы: {sec_to_pace(b['interval']) if b.get('interval') else 'н/д'} /км\n"
               f"⚡ Длительный: {sec_to_pace(b['long']) if b.get('long') else 'н/д'} /км")
        send_telegram(msg)
        return True
    except Exception as e:
        print("Импорт:", e)
        send_telegram("⚠️ Ошибка импорта: " + str(e)[:300])
        return False


# ===================== РЕШЕНИЕ О КОРРЕКТИРОВКЕ =====================
def parse_decision(text):
    status, reason, need = "норма", "нет", "нет"
    body = str(text)
    for line in str(text).splitlines():
        if line.strip().upper().startswith("РЕШЕНИЕ"):
            parts = [p.strip().lower() for p in line.split("|")]
            if len(parts) >= 4:
                status, reason, need = parts[1], parts[2], parts[3]
            body = body.replace(line, "")
    return clean_text(body), {"status": status, "reason": reason, "need": need}


def can_adjust():
    last = STATE.get("last_adjust") or ""
    if not last:
        return True
    try:
        prev = datetime.strptime(last, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        return (now() - prev).total_seconds() > ADJUST_COOLDOWN_H * 3600
    except Exception:
        return True


def maybe_adjust(decision, flags, note=""):
    if decision.get("need") != "да":
        return
    reason = decision.get("reason", "нет")
    hard = reason in ("болезнь", "травма")
    if not hard and not flags:
        send_telegram("🤔 Похоже, план стоит поправить, но объективных подтверждений мало.\n"
                      "Напиши /feel что именно беспокоит — или /newweek, чтобы пересобрать неделю вручную.")
        return
    if not can_adjust():
        send_telegram("⏳ План уже корректировался недавно. Следующая авто-корректировка будет доступна позже.\n"
                      "Если нужно срочно — напиши /newweek")
        return
    STATE["plan_backup"] = {"plan_week": STATE.get("plan_week") or {},
                            "plan_month": STATE.get("plan_month") or {}}
    STATE["last_adjust"] = now().strftime("%Y-%m-%d %H:%M")
    save_state()
    why = reason + ((": " + note) if note else "")
    if flags:
        why += " | данные: " + "; ".join(flags)
    send_telegram("🔄 МЕНЯЮ ПЛАН\nПричина: " + why)
    if hard or reason == "опережение":
        generate_month(reason=why, notify=True)
    generate_week(reason=why, notify=True)
    send_telegram("↩️ Вернуть прежний план: /undo_plan")


DECISION_RULE = ("\n\nПоследней строкой ОБЯЗАТЕЛЬНО добавь служебную строку без пояснений:\n"
                 "РЕШЕНИЕ|<плохо/норма/хорошо/отлично>|<болезнь/травма/усталость/погода/опережение/нет>|<да/нет>\n"
                 "Последнее поле = да, если план тренировок нужно изменить. "
                 "Ставь да при болезни, травме, явном перетренировании или стабильном опережении плана.")

ANALYSIS_TEMPLATE = """🏁 ИТОГ
<1-2 предложения о тренировке>

💪 ЧТО ПОЛУЧИЛОСЬ
• <пункт>
• <пункт>

⚠️ ЧТО НАСТОРОЖИЛО
• <пункт или "Критичных замечаний нет">

🩺 СОСТОЯНИЕ
<оценка восстановления по сну, HRV и пульсу покоя>

🎯 ЧТО ДЕЛАТЬ ДАЛЬШЕ
• <конкретный шаг на 1-2 дня>
• <конкретный шаг>"""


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


def get_weather(lat, lon, start_time_str):
    if not lat or not lon:
        return None
    try:
        s = str(start_time_str).replace("T", " ")
        date = s.split(" ")[0]
        hour = int(s.split(" ")[1][:2])
        r = requests.get("https://api.open-meteo.com/v1/forecast",
                         params={"latitude": lat, "longitude": lon,
                                 "hourly": "temperature_2m,wind_speed_10m,relative_humidity_2m",
                                 "past_days": 3, "forecast_days": 2, "timezone": "auto"}, timeout=20)
        h = r.json()["hourly"]
        key = date + "T" + str(hour).zfill(2) + ":00"
        if key in h["time"]:
            i = h["time"].index(key)
            return (str(h["temperature_2m"][i]) + "°C, ветер " + str(h["wind_speed_10m"][i]) +
                    " км/ч, влажность " + str(h["relative_humidity_2m"][i]) + "%")
    except Exception as e:
        print("Погода:", e)
    return None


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


def build_flags(cat, dist_km, dur_min, hr, rec):
    flags = []
    if rec.get("sleep_h") and rec["sleep_h"] < 6:
        flags.append("сон " + str(rec["sleep_h"]) + " ч (меньше 6)")
    if rec.get("hrv") and rec.get("hrv_base") and rec["hrv"] < rec["hrv_base"] * 0.85:
        flags.append("HRV " + str(rec["hrv"]) + " мс ниже нормы " + str(rec["hrv_base"]) + " мс")
    if rec.get("rhr") and rec.get("rhr_base") and rec["rhr"] >= rec["rhr_base"] + 5:
        flags.append("пульс покоя " + str(rec["rhr"]) + " при обычных " + str(rec["rhr_base"]))
    if cat == "Бег" and dist_km > 1 and dur_min > 5 and isinstance(hr, (int, float)) and hr > 60:
        eff = (dist_km * 1000.0 / dur_min) / hr
        hist = [r.get("eff") for r in (STATE.get("runs") or []) if r.get("eff")]
        if len(hist) >= 3:
            base = sorted(hist)[len(hist) // 2]
            if base > 0 and eff < base * 0.92:
                drop = int(round((1 - eff / base) * 100))
                flags.append("пульс выше обычного при том же темпе (эффективность ниже на " + str(drop) + "%)")
            elif base > 0 and eff > base * 1.06:
                flags.append("лёгкость выше обычной: темп даётся легче (опережение формы)")
    return flags


def build_metrics_text(cat, date_str, m, zones, splits, extras, weather, fluid, rec):
    t = "🏃 " + cat.upper() + " · " + date_str + "\n\n"
    t += "📏 Дистанция: " + str(m["dist"]) + " км\n"
    t += "⏱ Время: " + dur_text(m["dur"]) + "\n"
    if m["pace"] != "н/д":
        t += "⚡ Темп: " + m["pace"] + " /км\n"
    t += "🔥 Калории: " + str(m["cal"]) + "\n"
    t += "❤️ Пульс: средний " + str(m["hr"]) + " / макс " + str(m["hrmax"]) + "\n"
    if extras.get("cad"):
        t += "👟 Каденс: " + str(extras["cad"]) + " шаг/мин\n"
    if extras.get("power"):
        t += "💡 Мощность: " + str(extras["power"]) + " Вт\n"
    if extras.get("aerobic"):
        t += "📈 Аэробный эффект: " + str(extras["aerobic"]) + "\n"
    if weather:
        t += "🌡 Погода: " + weather + "\n"
    t += "💧 Потери жидкости: ~" + str(int(fluid)) + " мл\n"
    if zones:
        t += "\n❤️ ЗОНЫ ПУЛЬСА\n" + zones + "\n"
    if splits:
        t += "\n📊 СПЛИТЫ ПО КМ\n" + splits + "\n"
    if rec:
        t += "\n🩺 ВОССТАНОВЛЕНИЕ\n"
        if rec.get("sleep_h"):
            t += "😴 Сон: " + str(rec["sleep_h"]) + " ч\n"
        if rec.get("hrv"):
            t += "📉 HRV: " + str(rec["hrv"]) + " мс"
            if rec.get("hrv_base"):
                t += " (норма " + str(rec["hrv_base"]) + ")"
            t += "\n"
        if rec.get("rhr"):
            t += "❤️ Пульс покоя: " + str(rec["rhr"])
            if rec.get("rhr_base"):
                t += " (обычно " + str(rec["rhr_base"]) + ")"
            t += "\n"
    return t


def process_activity(activity, client):
    act_id = activity.get("activityId")
    cat = get_category((activity.get("activityType") or {}).get("typeKey", ""))
    date_str = str(activity.get("startTimeLocal", "")).replace("T", " ")[:16]
    dist_km = round((activity.get("distance") or 0) / 1000.0, 2)
    dur_min = round((activity.get("duration") or 0) / 60.0, 1)
    hr = activity.get("averageHR") or "н/д"
    hrmax = activity.get("maxHR") or "н/д"
    pace = mmss((dur_min * 60) / dist_km) if dist_km > 0.05 else "н/д"
    m = {"dist": dist_km, "dur": dur_min, "pace": pace, "hr": hr, "hrmax": hrmax,
         "cal": activity.get("calories") or 0}

    zones_txt = ""
    try:
        zones = client.get_activity_hr_in_timezones(act_id) or []
        parts = []
        for z in zones:
            secs = z.get("secsInZone") or 0
            if secs > 0:
                parts.append(str(z.get("zoneName")) + " " + mmss(secs))
        zones_txt = " · ".join(parts)
    except Exception as e:
        print("Зоны:", e)

    splits_txt = ""
    try:
        sp = (client.get_activity_splits(act_id) or {}).get("lapDTOs") or []
        lines = []
        for i, lap in enumerate(sp[:15], 1):
            d = (lap.get("distance") or 0) / 1000.0
            dur = lap.get("duration") or 0
            if d > 0.05:
                lines.append(str(i) + " км: " + mmss(dur / d) + " /км, пульс " + str(int(lap.get("averageHR") or 0)))
        splits_txt = "\n".join(lines)
    except Exception as e:
        print("Сплиты:", e)

    extras = {}
    try:
        ad = client.get_activity_details(act_id) or {}
        desc = {d.get("key"): d.get("metricsIndex") for d in ad.get("metricDescriptors", [])}
        cad, power = [], []
        for met in ad.get("activityDetailMetrics", []):
            vals = met.get("metrics", [])
            for k, idx in desc.items():
                if idx is not None and idx < len(vals) and isinstance(vals[idx], (int, float)):
                    if k == "directRunningCadence":
                        cad.append(vals[idx])
                    elif k == "directPower":
                        power.append(vals[idx])
        if cad:
            extras["cad"] = int(round(sum(cad) / len(cad)))
        if power:
            extras["power"] = int(round(sum(power) / len(power)))
    except Exception as e:
        print("Детали:", e)
    if activity.get("aerobicTrainingEffect"):
        extras["aerobic"] = round(activity["aerobicTrainingEffect"], 1)

    weather = get_weather(activity.get("startLatitude"), activity.get("startLongitude"), date_str)
    rec = get_recovery(client, today())
    flags = build_flags(cat, dist_km, dur_min, hr, rec)

    fluid = int(round((dur_min / 60.0) * 600 * 1.2, -1))
    if fluid > 0:
        w = get_water()
        w["target"] = int(w.get("target", BASE_WATER)) + fluid
        STATE["water"] = w

    metrics_text = build_metrics_text(cat, date_str, m, zones_txt, splits_txt, extras, weather, fluid, rec)
    send_telegram(metrics_text)

    goal = (STATE.get("profile") or {}).get("goal") or "не задана"
    prompt = ("Цель спортсмена: " + goal + "\n" +
              "Тренировка (цифры уже посчитаны и отправлены пользователю отдельно):\n" + metrics_text + "\n" +
              "Объективные отклонения: " + ("; ".join(flags) if flags else "нет") + "\n" +
              "Фокус недели: " + str((STATE.get("plan_week") or {}).get("focus") or "не задан") + "\n\n" +
              "Цифры заново НЕ перечисляй. Дай только разбор строго по шаблону:\n\n" +
              ANALYSIS_TEMPLATE + DECISION_RULE)
    body, decision = parse_decision(ask_gigachat(prompt))
    send_telegram(body)

    if cat == "Бег" and isinstance(hr, (int, float)) and dur_min > 5:
        runs = STATE.get("runs") or []
        entry = {"date": date_str, "dist": dist_km, "dur": dur_min, "hr": hr,
                 "hrmax": hrmax if isinstance(hrmax, (int, float)) else 0,
                 "eff": (dist_km * 1000.0 / dur_min) / hr,
                 "type": cat}
        if dist_km > 0.05:
            entry["pace_sec"] = int(round(dur_min * 60 / dist_km))
        runs.append(entry)
        STATE["runs"] = runs[-30:]
    STATE["last_analysis"] = {"date": date_str, "status": decision["status"], "reason": decision["reason"]}
    save_state()
    maybe_adjust(decision, flags)


def check_garmin(manual=False):
    try:
        client = garmin_login()
        acts = client.get_activities(0, 5) or []
        processed = list(STATE.get("processed") or [])
        first_run = len(processed) == 0
        new_count = 0
        for act in reversed(acts):
            aid = str(act.get("activityId"))
            if aid in processed:
                continue
            if first_run:
                processed.append(aid)
                continue
            process_activity(act, client)
            processed.append(aid)
            new_count += 1
            time.sleep(2)
        STATE["processed"] = processed[-300:]
        STATE["last_check"] = now().strftime("%Y-%m-%d %H:%M")
        STATE["last_error"] = ""
        save_state()
        if first_run:
            send_telegram("ℹ️ Первый запуск: старые тренировки помечены как обработанные. Новые буду разбирать автоматически.")
        if manual:
            send_telegram("✅ Проверка Garmin выполнена. Новых тренировок: " + str(new_count))
    except Exception as e:
        print("Garmin:", e)
        STATE["last_error"] = now().strftime("%Y-%m-%d %H:%M") + " — " + str(e)[:250]
        save_state()
        if manual:
            send_telegram("⚠️ Ошибка Garmin: " + str(e)[:400])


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


# ===================== УТРО И ВЕЧЕР =====================
def morning_check():
    try:
        client = garmin_login()
        rec = get_recovery(client, today())
        save_state()
        flags = build_flags("нет", 0, 0, "н/д", rec)
        if not flags:
            return
        prompt = ("Спортсмен ещё не тренировался сегодня. Данные восстановления: " + recovery_text(rec) + "\n" +
                  "Отклонения: " + "; ".join(flags) + "\n" +
                  "Цель: " + str((STATE.get("profile") or {}).get("goal") or "не задана") + "\n" +
                  "Фокус недели: " + str((STATE.get("plan_week") or {}).get("focus") or "не задан") + "\n\n" +
                  "Ответь строго по шаблону:\n\n"
                  "🩺 СОСТОЯНИЕ УТРОМ\n<1-2 предложения>\n\n"
                  "⚠️ НА ЧТО СМОТРЕТЬ\n• <пункт>\n\n"
                  "🎯 ЧТО ДЕЛАТЬ СЕГОДНЯ\n• <конкретно: тренировка по плану / легче / отдых>" +
                  DECISION_RULE)
        body, decision = parse_decision(ask_gigachat(prompt))
        send_telegram(body)
        maybe_adjust(decision, flags)
    except Exception as e:
        print("Утренняя проверка:", e)


def tomorrow_text():
    plan = STATE.get("plan_week") or {}
    days = plan.get("days") or []
    if len(days) < 7:
        return "📅 Плана на неделю пока нет. Напиши /newweek — соберу."
    idx = (now().weekday() + 1) % 7
    d = days[idx]
    txt = "🌙 ЗАВТРА ПО ПЛАНУ (" + DAY_FULL.get(d["day"], d["day"]) + ")\n\n"
    txt += day_card(d)
    if d["type"] != "Отдых":
        txt += "\n\n😴 Собери форму с вечера, выпей воды и ляг до 23:00."
    else:
        txt += "\n\n😴 Отдых тоже часть плана — выспись."
    return txt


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
                    send_telegram("💧 ВРЕМЯ ПИТЬ ВОДУ\n\nВыпито: " + str(w["amount"]) + " мл из " +
                                  str(w["target"]) + " мл\nОсталось: " + str(left) + " мл",
                                  reply_markup=water_markup())

            if n.hour == MORNING_HOUR and n.minute < 3:
                if mark("morning_done", d):
                    morning_check()

            if n.hour == EVENING_HOUR and EVENING_MIN <= n.minute < EVENING_MIN + 3:
                if mark("eve_done", d):
                    send_telegram(tomorrow_text())

            if n.hour in GARMIN_HOURS and n.minute < 2:
                if mark("garmin_done", d + "-" + str(n.hour)):
                    check_garmin()

            if n.day == 1 and n.hour == 7 and 10 <= n.minute < 15:
                if mark("plan_done", "m-" + n.strftime("%Y-%m")):
                    generate_month()

            if n.weekday() == 0 and n.hour == 7 and 10 <= n.minute < 15:
                if mark("plan_done", "w-" + week_key()):
                    generate_week()
        except Exception as e:
            print("Планировщик:", e)
        time.sleep(30)


# ===================== КОМАНДЫ =====================
HELP = ("🤖 КОМАНДЫ\n\n"
        "📅 /week — план на неделю\n"
        "📆 /month — план на месяц\n"
        "🌙 /tomorrow — что завтра\n"
        "🔄 /newweek /newmonth — пересобрать\n"
        "↩️ /undo_plan — вернуть прежний план\n"
        "📥 /import_history — импорт 30 тренировок\n\n"
        "💧 /water — вода сегодня\n\n"
        "🎯 /set_goal <текст> — цель\n"
        "🎯 /my_goal — моя цель\n\n"
        "🩺 /health — восстановление\n"
        "✍️ /feel <текст> — самочувствие\n"
        "🔍 /check — проверить Garmin\n"
        "⚙️ /status — диагностика\n\n"
        "Можно писать просто текстом — отвечу как тренер.")


def handle_feel(text):
    rec = STATE.get("recovery") or {}
    flags = build_flags("нет", 0, 0, "н/д", rec)
    prompt = ("Спортсмен сообщает: " + text + "\n" +
              "Данные восстановления: " + recovery_text(rec) + "\n" +
              "Объективные отклонения: " + ("; ".join(flags) if flags else "нет") + "\n" +
              "Цель: " + str((STATE.get("profile") or {}).get("goal") or "не задана") + "\n" +
              "Текущий фокус недели: " + str((STATE.get("plan_week") or {}).get("focus") or "не задан") + "\n\n" +
              "Ответь строго по шаблону:\n\n"
              "🩺 ОЦЕНКА\n<1-2 предложения>\n\n"
              "🎯 ЧТО ДЕЛАТЬ\n• <шаг>\n• <шаг>" + DECISION_RULE)
    body, decision = parse_decision(ask_gigachat(prompt))
    send_telegram(body)
    STATE["vars"] = {}
    save_state()
    maybe_adjust(decision, flags, note=text[:120])


def handle_chat(text):
    prompt = ("Вопрос или сообщение спортсмена: " + text + "\n" +
              "Его цель: " + str((STATE.get("profile") or {}).get("goal") or "не задана") + "\n" +
              "Восстановление: " + recovery_text() + "\n" +
              "Последние тренировки: " + recent_summary() + "\n" +
              "Фокус недели: " + str((STATE.get("plan_week") or {}).get("focus") or "не задан") + "\n\n" +
              "Ответь строго по шаблону:\n\n"
              "💬 ОТВЕТ\n<по делу, 2-4 предложения>\n\n"
              "🎯 ЧТО ДЕЛАТЬ\n• <конкретный шаг>\n• <конкретный шаг>" + DECISION_RULE)
    body, decision = parse_decision(ask_gigachat(prompt))
    send_telegram(body)
    maybe_adjust(decision, build_flags("нет", 0, 0, "н/д", STATE.get("recovery") or {}), note=text[:120])


def handle_update(update):
    if "callback_query" in update:
        cb = update["callback_query"]
        tg_api("answerCallbackQuery", {"callback_query_id": cb["id"]})
        msg = cb.get("message") or {}
        if str((msg.get("chat") or {}).get("id", "")) != TELEGRAM_CHAT_ID:
            return
        data = cb.get("data", "")
        if data == "water_custom":
            STATE["vars"] = {"waiting_water": True}
            save_state()
            send_telegram("Напиши число — сколько мл выпил (например, 350).")
        elif data.startswith("water_"):
            try:
                amount = int(data.split("_")[1])
            except Exception:
                return
            w = add_water(amount)
            left = max(0, int(w["target"]) - int(w["amount"]))
            edit_telegram(msg["chat"]["id"], msg["message_id"],
                          "✅ Записано " + str(amount) + " мл\nОсталось: " + str(left) + " мл")
        return

    msg = update.get("message") or {}
    text = (msg.get("text") or "").strip()
    if not text:
        return
    if str((msg.get("chat") or {}).get("id", "")) != TELEGRAM_CHAT_ID:
        return
    print("Сообщение:", text)

    if (STATE.get("vars") or {}).get("waiting_water") and not text.startswith("/"):
        STATE["vars"] = {}
        save_state()
        if text.isdigit():
            w = add_water(int(text))
            send_telegram("✅ Записано " + text + " мл\nВсего: " + str(w["amount"]) + " из " + str(w["target"]) + " мл")
        else:
            send_telegram("Это не число. Нажми /water и попробуй снова.")
        return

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
        send_telegram("💧 ВОДА СЕГОДНЯ\n\nВыпито: " + str(w["amount"]) + " мл\nНорма: " +
                      str(w["target"]) + " мл\nОсталось: " + str(left) + " мл", reply_markup=water_markup())
    elif text == "/week":
        send_telegram(render_week(STATE.get("plan_week")))
    elif text in ("/month", "/plan"):
        send_telegram(render_month(STATE.get("plan_month")))
    elif text == "/tomorrow":
        send_telegram(tomorrow_text())
    elif text == "/newweek":
        send_telegram("⏳ Пересобираю неделю...")
        generate_week(reason="запрос пользователя")
    elif text in ("/newmonth", "/newplan", "/recreate_plan") or text.startswith("/recreate_plan "):
        reason = text[len("/recreate_plan"):].strip() or "запрос пользователя"
        send_telegram("⏳ Пересобираю месяц...")
        generate_month(reason=reason)
        generate_week(reason="следствие смены месяца: " + reason)
    elif text == "/undo_plan":
        backup = STATE.get("plan_backup") or {}
        if backup:
            STATE["plan_week"] = backup.get("plan_week") or {}
            STATE["plan_month"] = backup.get("plan_month") or {}
            STATE["plan_backup"] = {}
            STATE["last_adjust"] = ""
            save_state()
            send_telegram("↩️ Вернул прежний план.")
            send_telegram(render_week(STATE.get("plan_week")))
        else:
            send_telegram("Резервной копии плана нет.")
    elif text == "/import_history":
        send_telegram("⏳ Импортирую последние 30 тренировок из Garmin... Это займёт ~1 минуту.")
        threading.Thread(target=import_history, kwargs={"count": 30}, daemon=True).start()
    elif text == "/health":
        send_telegram("🩺 ВОССТАНОВЛЕНИЕ\n\n" + recovery_text() + "\n\nОбновить: /check")
    elif text.startswith("/feel"):
        note = text[len("/feel"):].strip()
        if note:
            handle_feel(note)
        else:
            send_telegram("Напиши так: /feel заболел, болит горло, температура 37.5")
    elif text == "/check":
        send_telegram("⏳ Проверяю Garmin...")
        threading.Thread(target=check_garmin, kwargs={"manual": True}, daemon=True).start()
    elif text == "/status":
        w = get_water()
        b = get_baselines()
        runs = STATE.get("runs") or []
        run_count = len([r for r in runs if r.get("type") == "Бег" and r.get("pace_sec")])
        send_telegram("⚙️ ДИАГНОСТИКА\n\n" +
                      "🕒 Время бота: " + now().strftime("%Y-%m-%d %H:%M") + " (" + TZ_NAME + ")\n" +
                      "💧 Вода: " + str(w["amount"]) + "/" + str(w["target"]) + " мл\n" +
                      "⏰ Вода: " + ", ".join(str(h) + ":00" for h in WATER_HOURS) + "\n" +
                      "🌙 Завтрашний план: " + str(EVENING_HOUR) + ":" + str(EVENING_MIN).zfill(2) + "\n" +
                      "🔍 Garmin: " + ", ".join(str(h) + ":00" for h in GARMIN_HOURS) + "\n" +
                      "🏃 Всего тренировок: " + str(len(runs)) + "\n" +
                      "🏃 Беговых с пульсом и темпом: " + str(run_count) + "\n" +
                      "📊 Метод расчёта темпов: " + b["method"] + "\n" +
                      "⚡ Лёгкий: " + (sec_to_pace(b["easy"]) if b["easy"] else "н/д") + " /км\n" +
                      "⚡ Длительный: " + (sec_to_pace(b["long"]) if b.get("long") else "н/д") + " /км\n" +
                      "⚡ Темповый: " + (sec_to_pace(b["tempo"]) if b.get("tempo") else "н/д") + " /км\n" +
                      "⚡ Интервалы: " + (sec_to_pace(b["interval"]) if b.get("interval") else "н/д") + " /км\n" +
                      "❤️ Макс. пульс: " + (str(b["hr_max"]) if b["hr_max"] else "н/д") + "\n" +
                      "💾 Хранилище: " + ("GitHub Gist" if use_gist() else "локальный файл") + "\n" +
                      "🔍 Последняя проверка: " + (STATE.get("last_check") or "не было") + "\n" +
                      "⚠️ Ошибка Garmin: " + (STATE.get("last_error") or "нет") + "\n" +
                      "📅 Неделя: " + str((STATE.get("plan_week") or {}).get("week") or "нет") + "\n" +
                      "📆 Месяц: " + str((STATE.get("plan_month") or {}).get("month") or "нет") + "\n" +
                      "🔄 Последняя коррекция: " + (STATE.get("last_adjust") or "не было"))
    elif text in ("/help", "/start"):
        send_telegram(HELP)
    elif text.startswith("/"):
        send_telegram("Не знаю такую команду. Список: /help")
    else:
        handle_chat(text)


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


# ===================== ВЕБ-СЕРВЕР ДЛЯ RENDER =====================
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
