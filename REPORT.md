# Отчёт по очистке сайта и кабинета

База backend: `c0f5ed9` (`main`). База сайта: `21bd6a4` (`feature/animated-banner-mascot`, PR #172).
Ветка: `cursor/site-cleanup-fd61`. Публикация, push и deploy в этом задании не выполняются.

ИИ-чат, модели, лимиты, цены, генерация, авторизация, платежи, балансы, боты и техподдержка сохраняются.
Дизайн Cursor на сайте сохраняется. Работа ChatGPT после PR #172 в код не берётся.

## Где сейчас кабинет

Живой кабинет отдаёт сайт: `portal/public/kabinet/index.html`.
Копия в `neiroyaga-backend/tilda/02-kabinet.html` сайтом не отдаётся. Это старый блок для Tilda.
Основой остаётся кабинет сайта. Копию backend удаляю после закрытия таблицы ниже.

## Расхождения кабинета

| Место | Сайт `portal/public/kabinet/index.html` | Backend `tilda/02-kabinet.html` | Решение |
|---|---|---|---|
| Размер | 328908 байт, оболочка Cursor | 213575 байт, блок Tilda | Оставить сайт |
| Свои работы | `nyPrivateMediaBind`, токен не кладётся в адрес файла | `/api/works/file/` с токеном в query | Оставить сайт: файл уже отдаёт тот же API через прокси сайта |
| API | `https://neiroyaga-backend-production.up.railway.app` | тот же адрес | Вынести в одну настройку сайта |
| Разделы | Обзор, работы, кошелёк, сообщения, посты, друзья, уведомления, история, перенос, хранилище, промокоды, рефералы, поддержка, настройки | те же рабочие разделы, другое меню | Оставить рабочие разделы задания, социальные убрать |
| Хранилище | пункт меню и экран подписки | то же | Убрать из меню и экранов |
| Шапка Tilda | нет `dropOthers` и `hideTildaSearchButton` | есть | Копию backend не переносить |

Функции, которые есть только на сайте: `bindPrivateImages`, `walletPage`, `morePage`, `cabinetMotion` и соседние функции оболочки. Их оставляю.
Функции, которые есть только в backend-копии: `dropOthers`, `hideTildaSearchButton` и обработчики шапки Tilda. Их не переношу.

## Таблица до удаления

| Файл, маршрут или функция | Решение | Почему |
|---|---|---|
| `portal/public/kabinet/index.html` | оставить и почистить | Это действующий кабинет сайта |
| `tilda/02-kabinet.html` | удалить | Дубль кабинета, сайт его не отдаёт |
| `tilda/01-chat-ii.html` | перенести в `pages/01-chat-ii.html` | Backend отдаёт `/chat` |
| `GET /chat` | оставить, читать файл из `pages/` | Маршрут чата нужен |
| `tilda/03-lenta.html` | удалить | Лента снимается |
| `portal/public/lenta/index.html` | удалить, `/lenta` отвечает 301 на `/kabinet` | Сообщество снимается |
| `tilda/04-podderzhka.html` | перенести в `pages/04-podderzhka.html` | Поддержка остаётся, тесты читают этот файл |
| `tilda/05-centr-podderzhki.html` | перенести в `pages/05-centr-podderzhki.html` | Центр поддержки остаётся |
| `portal/public/druzheljubnaja-podderzhka-babayagaland` | оставить | Живая страница поддержки сайта |
| `portal/public/centr-podderzhki` | оставить | Живой центр поддержки сайта |
| `portal/public/aiayaga/index.html` | оставить чат, модели, генерацию; убрать ленту, личку и игровые ссылки | ИИ-чат и модели сохраняются |
| `html.nya-lock` с `.t-records`, `.t-rec`, `.t1370` | оставить только `.vb-nya` | Селекторы Tilda больше не нужны |
| `--t-text-font`, `--t-headline-font` | задать Manrope и Unbounded, подключить Google Fonts | Иначе `/chat` рисуется Times New Roman |
| `dropOthers`, `hideTildaSearchButton`, `.vb-q8m-tilda-hidden` | удалить вместе с копиями кабинета и ленты | Хаки шапки Tilda |
| Комментарии про блок T123 | удалить | Tilda больше не используется |
| `POST /api/cabinet/transfer-to-bot` | оставить, поправить комментарий | Перенос в бота остаётся |
| `support_pack/build_block.py` | писать в `pages/04-podderzhka.html` | Сборка поддержки остаётся |
| `/api/forum*`, `/api/hall*`, `/api/dm*` | удалить код маршрутов | Лента, зал и личка снимаются |
| `/api/heroes/*`, `heroes/` | удалить | Герои нужны стикерам и обложке профиля |
| `/api/account/look` | оставить аватар, убрать обложку | Аватар остаётся в настройках |
| `/api/works*`, `/api/chats*`, платежи, вход, поддержка | оставить | Это чат, работы, оплата и поддержка |
| Таблицы и миграции | оставить без изменений | Данные не удаляются |
| Игровые каталоги `games/`, `engine/`, игровые маршруты сайта | удалить код и ссылки | Игры снимаются с сайта |
| Сервисы Railway игр | не трогать | Список для владельца будет в конце отчёта |
| `/groups/lk-no11-vladeniya-baby-yagi-besplatnyj-sunduk-kursov` | удалить ссылку, если она есть | Закрытая зона Tilda Members, аналога нет |

## Ссылки бывшей Tilda

| Адрес | Решение |
|---|---|
| `/aiayaga` | Оставить, это ИИ-студия сайта |
| `/kabinet` | Оставить, это кабинет сайта |
| `/lenta` | 301 на `/kabinet` |
| `/dokument_augaai` | Оставить, страница сайта есть |
| `/druzheljubnaja-podderzhka-babayagaland` | Оставить, страница сайта есть |
| `/glavnoegeneratoraga2` | Оставить, страница ботов есть |
| `/avtorskie-prava-babayagaland` | Оставить |
| `/pravila-oplaty-i-nevozvrat` | Оставить |
| `/zaschita-personalnykh-dannykh` | Оставить |
| `/groups/lk-no11-vladeniya-baby-yagi-besplatnyj-sunduk-kursov` | Удалить ссылку |

## CORS

В коде `ALLOWED_ORIGINS` по умолчанию `*`. Это шире, чем `https://babayagaland.ru` и `https://www.babayagaland.ru`.
Значение переменной на Railway в этой проверке не прочитано. Настройки Railway не меняю.
