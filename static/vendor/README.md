# Сторонні бібліотеки

Лежать тут, щоб сторінки працювали без чужих сервісів. Правило безпеки (`warehouse/middleware.py`)
не пускає скрипти й стилі з інших адрес, тож нову бібліотеку теж треба покласти сюди.

| Папка | Бібліотека | Версія | Ліцензія |
|---|---|---|---|
| `bootstrap` | Bootstrap | 5.3.0 | MIT |
| `bootstrap-icons` | Bootstrap Icons | 1.11.3 | MIT |
| `chartjs` | Chart.js | див. перший рядок файла | MIT |
| `html5-qrcode` | html5-qrcode | 2.3.8 | Apache 2.0 |
| `qrcodejs` | QRCode.js | 1.0.0 | MIT |
| `tom-select` | Tom Select | 2.2.2 | Apache 2.0 |

Файли взято з npm без змін, прибрано лише рядок `sourceMappingURL`: без самих карт
`collectstatic` зупиняється з помилкою.
