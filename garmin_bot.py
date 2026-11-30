import os
import re
import json
import time
import uuid
import glob
import html
import threading
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
import urllib3
import garminconnect
from flask import Flask

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===================== НАСТРОЙКИ (из переменных окружения) =====================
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
BASE_WATER = 2000
ADJUST_COOLDOWN_H = 20

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_STATE = os.path.join(BASE_DIR, "state.json")
TOKEN_DIR = os.path.join(tempfile.gettempdir(), "garmin_tokens")
GIST_URL = "https://api.github.com/gists/" + GIST_ID
LOCK = threading.Lock()

DEFAULT_STATE = {
    "processed": [],
    "runs": [],
    "rhr_hist": [],
    "water": {"date": "", "amount": 0, "target": BASE_WATER},
    "profile": {"goal": ""},
    "plan_month": {},
    "plan_week": {},
    "plan_backup": {},
    "recovery": {},
    "vars": {},
    "water_sent": [],
    "garmin_done": [],
    "morning_done": [],
    "plan_done": [],
    "tg_offset": 0,
    "garmin_tokens": {},
    "last_adjust": "",
    "last_check": "",
    "last_error": "",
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
        res = tg_api("sendMessage", payload)
        if res.get("ok"):
            return
    parts = [text[i:i + 3500] for i in range(0, len(text), 3500)] or ["(пусто)"]
    for i, part in enumerate(parts):
        payload = {"chat_id": chat_id, "text": part}
        if reply_markup and i == len(parts) - 1:
            payload["reply_markup"] = reply_markup
        tg_api("sendMessage", payload)


def edit_telegram(chat_id, message_id, text):
    tg_api("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": str(text)[:3500]})


# ===================== GIGACHAT =====================
_giga = {"token": None, "exp": 0}

SYSTEM = ("Ты опытный беговой тренер и спортивный физиолог. Отвечай на русском языке. "
          "НЕ используй markdown (звёздочки, решётки, таблицы). "
          "Каждый раздел начинай с эмодзи и заголовка ЗАГЛАВНЫМИ. Пункты начинай с символа •. "
          "Пиши коротко и по делу, живым языком, обращайся на 'ты'. "
          "Используй ТОЛЬКО переданные цифры, ничего не выдумывай и не пересчитывай.")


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
                                "temperature": 0.6},
                          timeout=180, verify=False)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        return "❌ Ошибка GigaChat: " + str(e)


def clean_text(t):
    t = str(t).replace("**", "").replace("###", "").replace("##", "").replace("#", "")
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# ===================== ТАБЛИЦЫ И ПЛАНЫ =====================
def fit(s, w):
    s = str(s).replace("\n", " ").replace("|", "/").strip()
    return s[:w].ljust(w)


def make_table(headers, rows, widths):
    out = [" ".join(fit(h, w) for h, w in zip(headers, widths))]
    out.append("-" * (sum(widths) + len(widths) - 1))
    for r in rows:
        cells = list(r) + [""] * (len(widths) - len(r))
        out.append(" ".join(fit(c, w) for c, w in zip(cells, widths)))
    return "\n".join(x.rstrip() for x in out)


def parse_plan(raw):
    focus, note, rows, keys = "", "", [], []
    for line in str(raw).splitlines():
        line = line.strip().replace("**", "")
        if not line:
            continue
        low = line.lower()
        if low.startswith("фокус"):
            focus = line.split(":", 1)[-1].strip()
        elif low.startswith("заметка"):
            note = line.split(":", 1)[-1].strip()
        elif low.startswith("ключевая"):
            keys.append(line.split(":", 1)[-1].strip())
        elif "|" in line:
            cells = [c.strip() for c in line.split("|")]
            if len(cells) >= 3 and not low.startswith("день") and not low.startswith("нед"):
                rows.append(cells[:4])
    return {"focus": focus, "note": note, "rows": rows, "keys": keys, "raw": clean_text(raw)}


def render_week(plan, title=None):
    if not plan:
        return "📅 План на неделю ещё не готов. Напиши /newweek"
    if not plan.get("rows"):
        return plan.get("raw") or "📅 План пуст. Напиши /newweek"
    head = title or ("📅 НЕДЕЛЯ " + str(plan.get("week", "")))
    txt = head + "\n"
    if plan.get("focus"):
        txt += "🎯 Фокус: " + plan["focus"] + "\n"
    table = make_table(["ДНЬ", "ТИП", "ОБЪЁМ", "ЗОНА"], plan["rows"], [3, 12, 8, 6])
    txt += "\n<pre>" + html.escape(table) + "</pre>\n"
    if plan.get("note"):
        txt += "\n💡 " + plan["note"]
    return txt


def render_month(plan):
    if not plan:
        return "📆 План на месяц ещё не готов. Напиши /newplan"
    if not plan.get("rows"):
        return plan.get("raw") or "📆 План пуст. Напиши /newplan"
    txt = "📆 МЕСЯЦ " + str(plan.get("month", "")) + "\n"
    if plan.get("focus"):
        txt += "🎯 Цель месяца: " + plan["focus"] + "\n"
    table = make_table(["НЕД", "ФОКУС", "БЕГ", "СИЛ/К"], plan["rows"], [3, 12, 7, 7])
    txt += "\n<pre>" + html.escape(table) + "</pre>\n"
    if plan.get("keys"):
        txt += "\n🔑 Ключевые тренировки:\n"
        for k in plan["keys"][:6]:
            txt += "• " + k + "\n"
    if plan.get("note"):
        txt += "\n💡 " + plan["note"]
    return txt


WEEK_PROMPT = """Составь план тренировок на неделю {week}.
Цель спортсмена: {goal}
Фокус месяца: {mfocus}
Последние тренировки: {recent}
Восстановление сейчас: {rec}
Причина корректировки: {reason}

Верни ответ СТРОГО в таком формате, без markdown и без лишних строк:
ФОКУС: <одна строка до 60 символов>
ПН | <тип до 12 символов> | <объём до 8 символов> | <зона до 6 символов>
ВТ | <тип> | <объём> | <зона>
СР | <тип> | <объём> | <зона>
ЧТ | <тип> | <объём> | <зона>
ПТ | <тип> | <объём> | <зона>
СБ | <тип> | <объём> | <зона>
ВС | <тип> | <объём> | <зона>
ЗАМЕТКА: <одна строка до 90 символов>

Типы короткие: Бег легко, Интервалы, Темповый, Длительный, Силовая, Кардио, Отдых.
Вместо плавания используй кардио (велотренажёр, эллипс).
Если есть болезнь или травма — убери интенсивность, оставь лёгкую активность или отдых."""

MONTH_PROMPT = """Составь план тренировок на месяц {month}.
Цель спортсмена: {goal}
Последние тренировки: {recent}
Восстановление: {rec}
Причина корректировки: {reason}

Верни ответ СТРОГО в таком формате, без markdown и без лишних строк:
ФОКУС: <одна строка до 60 символов>
1 | <фокус недели до 12 символов> | <бег км до 7 символов> | <сил/кардио до 7 символов>
2 | <фокус> | <бег км> | <сил/кардио>
3 | <фокус> | <бег км> | <сил/кардио>
4 | <фокус> | <бег км> | <сил/кардио>
КЛЮЧЕВАЯ 1: <строка до 70 символов>
КЛЮЧЕВАЯ 2: <строка до 70 символов>
КЛЮЧЕВАЯ 3: <строка до 70 символов>
ЗАМЕТКА: <одна строка до 90 символов>

Схема: 3 недели нагрузки + 1 разгрузочная. Плавание заменяй на кардио.
В колонке СИЛ/К пиши например "2/1" (силовых/кардио)."""


def recent_summary():
    runs = STATE.get("runs") or []
    if not runs:
        return "нет данных"
    out = []
    for r in runs[-5:]:
        out.append(str(r.get("date")) + ": " + str(r.get("dist")) + " км, " +
                   mmss((r.get("dur") or 0) * 60) + ", пульс " + str(r.get("hr")))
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


def generate_week(reason="плановая неделя", notify=True):
    goal = (STATE.get("profile") or {}).get("goal") or "общая форма"
    prompt = WEEK_PROMPT.format(week=week_key(), goal=goal,
                                mfocus=(STATE.get("plan_month") or {}).get("focus") or "не задан",
                                recent=recent_summary(), rec=recovery_text(), reason=reason)
    plan = parse_plan(ask_gigachat(prompt))
    if not plan["rows"] and (STATE.get("plan_week") or {}).get("rows"):
        send_telegram("⚠️ Не удалось пересобрать неделю, оставляю прежний план. Попробуй /newweek ещё раз.")
        return STATE["plan_week"]
    plan["week"] = week_key()
    plan["reason"] = reason
    STATE["plan_week"] = plan
    save_state()
    if notify:
        send_telegram(render_week(plan), mono=True)
    return plan


def generate_month(reason="начало месяца", notify=True):
    goal = (STATE.get("profile") or {}).get("goal") or "общая форма"
    prompt = MONTH_PROMPT.format(month=now().strftime("%Y-%m"), goal=goal,
                                 recent=recent_summary(), rec=recovery_text(), reason=reason)
    plan = parse_plan(ask_gigachat(prompt))
    if not plan["rows"] and (STATE.get("plan_month") or {}).get("rows"):
        send_telegram("⚠️ Не удалось пересобрать месяц, оставляю прежний план. Попробуй /newplan ещё раз.")
        return STATE["plan_month"]
    plan["month"] = now().strftime("%Y-%m")
    plan["reason"] = reason
    STATE["plan_month"] = plan
    save_state()
    if notify:
        send_telegram(render_month(plan), mono=True)
    return plan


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
        runs.append({"date": date_str, "dist": dist_km, "dur": dur_min, "hr": hr,
                     "eff": (dist_km * 1000.0 / dur_min) / hr})
        STATE["runs"] = runs[-20:]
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


# ===================== УТРЕННЯЯ ОЦЕНКА СОСТОЯНИЯ =====================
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
        "🎯 /set_goal <текст> — задать цель\n"
        "🎯 /my_goal — показать цель\n\n"
        "💧 /water — вода сейчас\n\n"
        "📅 /week — план на неделю\n"
        "📆 /plan — план на месяц\n"
        "🔄 /newweek — пересобрать неделю\n"
        "🔄 /newplan — пересобрать месяц\n"
        "↩️ /undo_plan — вернуть прежний план\n\n"
        "🩺 /health — сон, HRV, пульс покоя\n"
        "✍️ /feel <текст> — самочувствие (болезнь, травма)\n"
        "🔍 /check — проверить Garmin сейчас\n"
        "⚙️ /status — диагностика\n\n"
        "Можно писать и просто текстом — отвечу как тренер.")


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
            STATE["profile"] = {"goal": goal}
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
        send_telegram(render_week(STATE.get("plan_week")), mono=True)
    elif text == "/plan":
        send_telegram(render_month(STATE.get("plan_month")), mono=True)
    elif text == "/newweek":
        send_telegram("⏳ Пересобираю неделю...")
        generate_week(reason="запрос пользователя")
    elif text in ("/newplan", "/recreate_plan") or text.startswith("/recreate_plan "):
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
            send_telegram(render_week(STATE.get("plan_week")), mono=True)
        else:
            send_telegram("Резервной копии плана нет.")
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
        send_telegram("⚙️ ДИАГНОСТИКА\n\n" +
                      "🕒 Время бота: " + now().strftime("%Y-%m-%d %H:%M") + " (" + TZ_NAME + ")\n" +
                      "💧 Вода: " + str(w["amount"]) + "/" + str(w["target"]) + " мл\n" +
                      "⏰ Вода: " + ", ".join(str(h) + ":00" for h in WATER_HOURS) + "\n" +
                      "🔍 Garmin: " + ", ".join(str(h) + ":00" for h in GARMIN_HOURS) + "\n" +
                      "💾 Хранилище: " + ("GitHub Gist" if use_gist() else "локальный файл") + "\n" +
                      "🔑 Токены Garmin: " + ("есть" if STATE.get("garmin_tokens") else "нет") + "\n" +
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
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=telegram_listener, daemon=True).start()
    print("Веб-сервер на порту", PORT)
    app.run(host="0.0.0.0", port=PORT)
