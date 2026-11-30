import os
import json
import time
import uuid
import threading
import requests
import urllib3
import garminconnect
from datetime import datetime
from flask import Flask

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===== НАСТРОЙКИ (берутся из переменных Render, здесь заглушки) =====
GARMIN_EMAIL = os.getenv("GARMIN_EMAIL", "")
GARMIN_PASSWORD = os.getenv("GARMIN_PASSWORD", "")
GIGACHAT_AUTH_KEY = os.getenv("GIGACHAT_AUTH_KEY", "")
GIGACHAT_MODEL = os.getenv("GIGACHAT_MODEL", "GigaChat-2")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", ""))

# Пути к файлам (исправлено __file__)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "processed.json")
WATER_FILE = os.path.join(BASE_DIR, "water.json")
PROFILE_FILE = os.path.join(BASE_DIR, "profile.json")
PLAN_FILE = os.path.join(BASE_DIR, "plan_month.json")
STATE_VAR_FILE = os.path.join(BASE_DIR, "state_vars.json")

# ===== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =====
def load_json(filepath, default):
    if os.path.exists(filepath):
        try:
            with open(filepath, encoding="utf-8") as f:
                return json.load(f)
        except:
            return default
    return default

def save_json(filepath, data):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def send_telegram(text, chat_id=TELEGRAM_CHAT_ID, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage", json=payload, timeout=30)
    except Exception as e:
        print(f"⚠️ Ошибка Telegram: {e}")

def edit_telegram(chat_id, message_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText", json=payload, timeout=30)
    except Exception as e:
        print(f"⚠️ Ошибка редактирования Telegram: {e}")

def get_gigachat_token():
    url = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
    # ИСПРАВЛЕНО: убраны пробелы в ключах словаря и значениях
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "RqUID": str(uuid.uuid4()),
        "Authorization": f"Basic {GIGACHAT_AUTH_KEY}"
    }
    try:
        resp = requests.post(url, headers=headers, data={"scope": "GIGACHAT_API_PERS"}, timeout=30, verify=False)
        resp.raise_for_status()
        return resp.json()["access_token"]
    except Exception as e:
        print(f"❌ Ошибка токена GigaChat: {e}")
        return None

def ask_gigachat(prompt):
    token = get_gigachat_token()
    if not token: return "❌ Нет связи с GigaChat."
    url = "https://api.giga.chat/v1/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    payload = {
        "model": GIGACHAT_MODEL,
        "messages": [
            {"role": "system", "content": "Ты профессиональный беговой тренер. Отвечай на русском языке, используя структурированный текст."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.7
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=120, verify=False)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    except Exception as e:
        return f"❌ Ошибка GigaChat: {e}"

def get_weather(lat, lon, start_time_str):
    if not lat or not lon: return "Погода неизвестна (нет GPS)."
    try:
        date = start_time_str.split(" ")[0]
        hour = int(start_time_str.split(" ")[1].split(":")[0])
        url = f"https://archive-api.open-meteo.com/v1/archive?latitude={lat}&longitude={lon}&start_date={date}&end_date={date}&hourly=temperature_2m,relative_humidity_2m,wind_speed_10m"
        resp = requests.get(url, timeout=10).json()
        temps = resp["hourly"]["temperature_2m"]
        if hour < len(temps):
            return f"Темп: {temps[hour]}°C, Ветер: {resp['hourly']['wind_speed_10m'][hour]} км/ч"
    except:
        return "Погода неизвестна."
    return "Погода неизвестна."

def get_category(act_type):
    act_type = str(act_type).lower()
    if "running" in act_type: return "Бег"
    if "strength" in act_type or "indoor_cardio" in act_type: return "Силовая"
    if "swimming" in act_type: return "Плавание"
    if "walking" in act_type or "hiking" in act_type: return "Ходьба"
    return "Кардио"

def process_activity(activity, client):
    act_id = activity.get("activityId")
    act_type = activity.get("activityType", {}).get("typeKey", "unknown")
    cat = get_category(act_type)
    date_str = activity.get("startTimeLocal", "")
    metrics = {
        "Тип": cat,
        "Дистанция (км)": round(activity.get("distance", 0) / 1000, 2),
        "Время (мин)": round(activity.get("duration", 0) / 60, 1),
        "Темп": round((activity.get("duration", 0) / 60) / (activity.get("distance", 1) / 1000), 2) if activity.get("distance", 0) > 0 else "н/д",
        "Калории": activity.get("calories", 0),
        "Ср. пульс": activity.get("averageHR", "н/д"),
        "Макс. пульс": activity.get("maxHR", "н/д"),
    }
    details = "\n**ДЕТАЛИ:**\n"
    details += f"- Погода: {get_weather(activity.get('startLatitude'), activity.get('startLongitude'), date_str)}\n"
    try:
        zones = client.get_activity_hr_in_timezones(act_id)
        if zones:
            details += "- Зоны: " + ", ".join([f"{z['zoneName']}: {round(z['secsInZone']/60, 1)}м" for z in zones if z['secsInZone'] > 0]) + "\n"
    except: pass
    try:
        act_details = client.get_activity_details(act_id)
        if act_details and "activityDetailMetrics" in act_details:
            met = act_details["activityDetailMetrics"]
            desc = {d["key"]: d.get("metricsIndex") for d in act_details.get("metricDescriptors", [])}
            cad, pow = [], []
            for m in met:
                vals = m.get("metrics", [])
                for k, i in desc.items():
                    if i is not None and i < len(vals) and isinstance(vals[i], (int, float)):
                        if k == "directRunningCadence": cad.append(vals[i])
                        elif k == "directPower": pow.append(vals[i])
            if cad: details += f"- Каденс: {round(sum(cad)/len(cad))} шаг/мин\n"
            if pow: details += f"- Мощность: {round(sum(pow)/len(pow))} Вт\n"
    except: pass
    
    dur = metrics["Время (мин)"]
    fluid_ml = round((dur / 60) * 600 * 1.2, -1)
    details += f"- Вода за тренировку: ~{fluid_ml} мл\n"
    
    water = load_json(WATER_FILE, {"date": datetime.now().strftime("%Y-%m-%d"), "amount": 0, "target": 2000})
    if water["date"] == datetime.now().strftime("%Y-%m-%d"):
        water["target"] += fluid_ml
        save_json(WATER_FILE, water)
        
    goal = load_json(PROFILE_FILE, {}).get("goal", "Не задана")
    prompt = f"Цель: {goal}\n**СУХИЕ ДАННЫЕ:**\n{json.dumps(metrics, ensure_ascii=False, indent=2)}\n{details}\n\nСначала выведи все цифры, затем анализ."
    print(f"🧠 Анализ {cat}...")
    analysis = ask_gigachat(prompt)
    send_telegram(f"🏃 **{cat}** ({date_str})\n\n{analysis}")

def check_garmin():
    try:
        client = garminconnect.Garmin(GARMIN_EMAIL, GARMIN_PASSWORD)
        client.login()
        processed = set(load_json(STATE_FILE, []))
        acts = client.get_activities(0, 3)
        for act in reversed(acts):
            aid = str(act["activityId"])
            if aid not in processed:
                process_activity(act, client)
                processed.add(aid)
                save_json(STATE_FILE, list(processed))
                time.sleep(2)
    except Exception as e:
        print(f"⚠️ Ошибка Garmin: {e}")

def scheduler():
    last_water_hour = -1
    print("🚀 Планировщик запущен. Ждем событий...")
    while True:
        now = datetime.now()
        current_hour = now.hour
        
        if current_hour in [9, 12, 15, 18, 21] and current_hour != last_water_hour:
            water = load_json(WATER_FILE, {"date": now.strftime("%Y-%m-%d"), "amount": 0, "target": 2000})
            if water["date"] != now.strftime("%Y-%m-%d"):
                water = {"date": now.strftime("%Y-%m-%d"), "amount": 0, "target": 2000}
                save_json(WATER_FILE, water)
            left = max(0, water["target"] - water["amount"])
            text = f"💧 Время пить воду!\nВыпито: {water['amount']} мл из {water['target']} мл.\nОсталось: {left} мл."
            markup = {"inline_keyboard": [
                [{"text": "💧 200 мл", "callback_data": "water_200"}, {"text": "💧 400 мл", "callback_data": "water_400"}],
                [{"text": "💧 500 мл", "callback_data": "water_500"}, {"text": "🚰 Свой объем", "callback_data": "water_custom"}]
            ]}
            send_telegram(text, reply_markup=markup)
            last_water_hour = current_hour
            print(f"💧 Напоминание о воде отправлено в {current_hour}:00")
            
        if 7 <= current_hour < 22 and current_hour % 3 == 0 and now.minute < 1:
            check_garmin()
            
        if now.day == 1 and current_hour == 7 and now.minute < 1:
            if load_json(PLAN_FILE, {}).get("month") != now.strftime("%Y-%m"):
                res = ask_gigachat(f"Составь план тренировок на месяц {now.strftime('%Y-%m')}. Включи бег, силовые и кардио.")
                save_json(PLAN_FILE, {"month": now.strftime("%Y-%m"), "text": res})
                send_telegram("📆 План на месяц готов!")
        time.sleep(30)

def handle_update(update):
    if "callback_query" in update:
        cb = update["callback_query"]
        data = cb["data"]
        if data.startswith("water_"):
            if data == "water_custom":
                send_telegram("Напиши число (например, 350), сколько мл ты выпил.")
                state = load_json(STATE_VAR_FILE, {})
                state["waiting_water"] = True
                save_json(STATE_VAR_FILE, state)
                return
            amount = int(data.split("_")[1])
            water = load_json(WATER_FILE, {"date": datetime.now().strftime("%Y-%m-%d"), "amount": 0, "target": 2000})
            water["amount"] += amount
            save_json(WATER_FILE, water)
            left = max(0, water["target"] - water["amount"])
            edit_telegram(cb["message"]["chat"]["id"], cb["message"]["message_id"], f"✅ Записано {amount} мл. Осталось: {left} мл.")
        elif data in ["plan_week", "plan_month"]:
            plan = load_json(PLAN_FILE, {})
            send_telegram(plan.get("text", "План еще не готов.")[:4000])
        return
        
    if "message" not in update or "text" not in update["message"]: return
    msg = update["message"]
    text = msg["text"]
    if str(msg["chat"]["id"]) != TELEGRAM_CHAT_ID: return
    print(f"👤 {text}")
    
    state = load_json(STATE_VAR_FILE, {})
    if state.get("waiting_water"):
        state["waiting_water"] = False
        save_json(STATE_VAR_FILE, state)
        try:
            water = load_json(WATER_FILE, {"date": datetime.now().strftime("%Y-%m-%d"), "amount": 0, "target": 2000})
            water["amount"] += int(text)
            save_json(WATER_FILE, water)
            send_telegram(f"✅ Записано {text} мл.")
        except: 
            send_telegram("Ошибка. Введи число.")
        return
        
    if text.startswith("/set_goal"):
        save_json(PROFILE_FILE, {"goal": text.replace("/set_goal", "").strip()})
        send_telegram("✅ Цель сохранена!")
    elif text == "/my_goal":
        send_telegram(f"🎯 Цель: {load_json(PROFILE_FILE, {}).get('goal', 'Не задана')}")
    elif text == "/water":
        w = load_json(WATER_FILE, {"amount":0, "target":2000})
        send_telegram(f"💧 Выпито: {w['amount']} мл из {w['target']} мл.")
    elif text == "/view_plan":
        markup = {"inline_keyboard": [[{"text": "📅 На неделю", "callback_data": "plan_week"}, {"text": "📆 На месяц", "callback_data": "plan_month"}]]}
        send_telegram("Какой план показать?", reply_markup=markup)
    elif text == "/help":
        send_telegram("/set_goal\n/my_goal\n/water\n/view_plan")
    else:
        send_telegram(ask_gigachat(text))

def telegram_listener():
    print("📡 Слушатель Telegram запущен...")
    last_id = 0
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates?offset={last_id}&timeout=30", timeout=40).json()
            for up in r.get("result", []):
                last_id = up["update_id"] + 1
                handle_update(up)
        except: 
            time.sleep(5)

# ===== ХАК ДЛЯ RENDER: Веб-сервер, чтобы сервис не засыпал =====
app = Flask(__name__)

@app.route("/")
@app.route("/health")
def health():
    return "OK", 200

# ИСПРАВЛЕНО: __name__ и __file__
if __name__ == "__main__":
    print("Запуск бота и планировщика...")
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=telegram_listener, daemon=True).start()
    
    port = int(os.environ.get("PORT", 10000))
    print(f"Веб-сервер запущен на порту {port}")
    app.run(host="0.0.0.0", port=port)