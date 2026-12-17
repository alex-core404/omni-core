"""Read-only RouterAI billing check on the Omni server. Never print keys or response bodies."""
import os
import httpx
from dotenv import dotenv_values

def check():
    key = os.getenv("ROUTERAI_API_KEY") or dotenv_values(".env").get("ROUTERAI_API_KEY")
    if not key:
        print("Ключ Studio недоступен для проверки")
        return
    response = httpx.get("https://routerai.ru/api/v1/credits",
                         headers={"Authorization": "Bearer " + key}, timeout=8)
    if response.status_code != 200:
        print("Проверка RouterAI, HTTP", response.status_code)
        return
    body = response.json()
    data = body.get("data", body)
    values = {k:float(data[k]) for k in ("balance","remaining","total_credits","total_usage","credits","limit","usage")
              if isinstance(data,dict) and data.get(k) is not None}
    print("RouterAI", values or "Нет данных о балансе")

if __name__ == "__main__":
    try:
        check()
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        print("Проверка баланса RouterAI не удалась")
