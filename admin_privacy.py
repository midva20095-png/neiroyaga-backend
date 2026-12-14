"""Owner-only inventory of browser storage used by the website.

No visitor tracking, cookie values, account identifiers or additional DB.
This is a source-code inventory, not live browser telemetry.
"""
from fastapi import Request
from fastapi.responses import JSONResponse

# Source: migrated frontend fdd671f; existing authentication in main.py.
POLICY_VERSION = "v3"
INVENTORY = (
    {"name":"ny_cookie_choice","kind":"Cookie","purpose":"Версия, выбранные категории и срок настроек cookie","retention":"180 дней","location":"Браузер, текущий домен","source":"portal/public/site-consent.js"},
    {"name":"ny-cookie-choice","kind":"localStorage","purpose":"Запасное хранение выбора, если cookie недоступны","retention":"180 дней, с проверкой срока при чтении","location":"Браузер, текущий домен","source":"portal/public/site-consent.js"},
    {"name":"nyt_email / neiro_user_email / nyt_token","kind":"localStorage","purpose":"Вход в существующий аккаунт; токен используется для авторизации API","retention":"До выхода или удаления; сервер проверяет действительность токена","location":"Браузер; действующий backend проверяет токен","source":"portal/public/kabinet/index.html; portal/public/aiayaga/index.html; portal/public/lenta/index.html"},
    {"name":"ny13-motion","kind":"localStorage","purpose":"Настройка движения на главной","retention":"До изменения или очистки","location":"Браузер, текущий домен","source":"portal/index.html"},
    {"name":"nyt_ref / nyk_tg","kind":"localStorage","purpose":"Реферальный код и сохранённый Telegram для кабинета","retention":"По текущей логике клиента, до удаления или очистки","location":"Браузер, текущий домен","source":"portal/public/kabinet/index.html"},
    {"name":"nya_model / nya_vaspect / nya_vdur / nya_iq / nya_aspect / nya_st_motion и другие nya_*","kind":"localStorage","purpose":"Настройки моделей, генераций и интерфейса ИИ-студии; локальные данные текущих задач","retention":"По логике конкретного инструмента","location":"Браузер; запросы генераций обрабатывает действующий backend","source":"portal/public/aiayaga/index.html"},
    {"name":"nyt_cache / nyt_works / nyt_works_synced","kind":"localStorage","purpose":"Локальный кэш и синхронизация работ","retention":"По логике клиента","location":"Браузер; сохранённые работы обслуживает действующий backend","source":"portal/public/kabinet/index.html; portal/public/aiayaga/index.html"},
    {"name":"Игровые ключи, включая nyarc.v2.*, ny-retrocat-*, np_motion","kind":"localStorage","purpose":"Настройки и сохранения игр","retention":"До изменения или очистки по логике игры","location":"Браузер, текущий домен","source":"portal/public/glavnaymenuigr/ и самостоятельные игры"},
    {"name":"Ключи liveStorageKey и локального состояния поддержки","kind":"localStorage","purpose":"Состояние диалога и восстановление работы клиента поддержки","retention":"По логике клиента поддержки","location":"Браузер; действующий сервис поддержки обслуживает диалоги","source":"portal/public/druzheljubnaja-podderzhka-babayagaland/index.html; portal/public/centr-podderzhki/index.html"},
    {"name":"ny_admin","kind":"sessionStorage","purpose":"Сессия владельца или сотрудника админки","retention":"Вкладка браузера; серверная сессия имеет собственный срок","location":"Браузер админки; хеш сессии в действующем PostgreSQL","source":"admin_panel.html; admin_security.py"},
)

def install(app, check_admin):
    @app.get("/api/admin/privacy")
    async def privacy_inventory(request: Request):
        headers = {"Cache-Control": "no-store"}
        if not check_admin(request):
            return JSONResponse({"ok":False,"error":"Войдите в админку"},status_code=401,headers=headers)
        if getattr(request.state,"admin_role",None) != "owner":
            return JSONResponse({"ok":False,"error":"Недостаточно прав"},status_code=403,headers=headers)
        return JSONResponse({
            "ok":True,
            "policy_version":POLICY_VERSION,
            "inventory_type":"source_code",
            "scope":"Проверенные основные механизмы хранения; не полный снимок браузера",
            "analytics_enabled_by_cookie_module":True,
            "advertising_enabled_by_cookie_module":True,
            "server_acknowledgement_log":False,
            "retention_days":180,
            "user_controls":["Принять все","Только необходимые","Настроить","Сохранить настройки","Сбросить выбор"],
            "frontend_release_verified":False,
            "items":list(INVENTORY),
        },headers=headers)
