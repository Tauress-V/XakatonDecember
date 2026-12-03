# FoodFlow

FoodFlow — аналитическая платформа для университетских столовых, кафе и других точек питания. Проект загружает продажи, производство и списания в SQLite, прогнозирует нагрузку и спрос, подбирает производственные партии и формирует рекомендации для кампуса.

Стек проекта — Python 3.11+, SQLite, SQLAlchemy 2.x, Pandas, Pytest и Git. Интерфейс на Streamlit, графики на Plotly и предзаказы относятся к следующим этапам.

## Запуск

Команды выполняются из корня проекта. Создайте окружение командой `python -m venv .venv` и активируйте его. В PowerShell используйте `.\.venv\Scripts\Activate.ps1`, в Bash — `source .venv/bin/activate`.

```bash
python -m pip install -r requirements.txt
python -m scripts.init_db
python -m scripts.import_dataset
python -m scripts.cli
python -m pytest
```

По умолчанию база хранится в `data/processed/foodflow.sqlite3`, а исходные файлы читаются из `data/raw/`. Настройки путей и названия демонстрационных объектов заданы в `core/config.py`. Инициализация, импорт и консоль принимают `--db`. Импорт также принимает `--dataset-dir`, `--university`, `--campus` и `--cafeteria`.

```bash
python -m scripts.import_dataset --db data/processed/other.sqlite3 --dataset-dir data/raw
```

Импорт печатает статус каждого CSV и контрольные итоги по всей базе. Тесты создают отдельные временные SQLite-файлы.

## Структура

| Путь | Назначение |
|---|---|
| `core/config.py` | Пути, демонстрационные настройки и начальная классификация |
| `core/database/models.py` | ORM-модели и ограничения SQLite |
| `core/database/connection.py` | Создание таблиц, справочника и проверка целостности |
| `core/database/repository.py` | Запросы и обновление настроек для других модулей |
| `core/adapters/` | Чтение и проверка CSV столовой, кафе и унифицированного формата |
| `core/importer.py` | Транзакции импорта, сопоставление сущностей и история загрузок |
| `core/analytics.py` | Показатели чеков, продаж, производства и списаний |
| `core/traffic.py` | Временные ряды, тепловые карты, пики и корреляции со сдвигом |
| `core/substitutes.py` | Сравнение направленных пар блюд и анализ потока и продаж заменителя |
| `core/forecast.py` | Прогноз числа чеков и нагрузки, динамика и проверка прогноза |
| `core/production.py` | Спрос по блюдам, подбор партий, сравнение сценариев и проверка производства |
| `core/recommendations.py` | Правила балансировки, недельный план и экспорт CSV |
| `core/economics.py` | Расчёты производства, условного перенаправления, выручки и списаний в Decimal |
| `scripts/` | Команды инициализации, импорта и консоль разработчика |
| `data/raw/` | Четыре исходных CSV и оригинальный README.txt |
| `data/processed/` | Локальная база и результаты обработки |
| `tests/` | Контрольные числа, целостность, повторный импорт и подключение нового заведения |
| `app.py`, `views/`, `assets/` | Точка входа и каталоги для будущего интерфейса |

## Схема данных

| Таблицы | Назначение и связи |
|---|---|
| `universities`, `campuses` | Один университет может иметь несколько кампусов |
| `venues`, `campus_venues` | Заведение может быть связано с несколькими кампусами, кампус — с несколькими заведениями |
| `menu_items`, `categories` | У каждого заведения своё меню. Категория блюда необязательна |
| `receipts` | Один заголовок на пару `venue_id` и `external_receipt_id`. Местное время покупки и время обслуживания принадлежат чеку |
| `receipt_items` | Каждая строка покупки ссылается на чек и блюдо того же заведения и хранит количество и цену в момент покупки |
| `production` | Производство и списания с исторической себестоимостью. Одна запись на блюдо и дату |
| `dish_substitutes` | Направленная пара позиций меню. При импорте каждое учебное соответствие применяется к каждому кафе |
| `data_sources` | Источник заведения и отметка последней успешной загрузки в UTC. Поле `column_mapping` зарезервировано для будущих конфигураций |
| `import_batches` | Имя входного файла, SHA-256, область загрузки, число строк и отметка времени в UTC |

Выручка позиции определяется как `quantity × unit_price_rub` по её исторической цене. Обновление цены в `menu_items` меняет только справочник меню. Для подсчёта числа покупок используются чеки, поскольку один чек может включать несколько позиций. Поле `capacity_per_hour` означает количество заказов, которое заведение может обслужить за час.

## Как работает импорт

Адаптеры считывают UTF-8 CSV с запятыми, в том числе файлы с BOM. Они проверяют заголовки, число полей, типы, даты и допустимые значения. Адаптеры продаж приводят каждую позицию к `SaleLine`. В адаптер кафе добавлена группировка по `location`. Загрузчик хранит чеки, позиции и меню всех заведений в общих таблицах. При добавлении нового формата адаптер может переиспользовать `SaleLine` и передать данные загрузчику с идентификатором зарегистрированного заведения.

В демонстрационном импорте четыре файла обрабатываются в одной транзакции. При ошибке данные, новые заведения и отметки об импорте откатываются вместе. Создание таблиц и заполнение справочника категорий выполняются отдельной транзакцией. SQLite проверяет внешние ключи при записи, а перед завершением загрузчик также проверяет целостность ссылок и совпадение заведения чека с заведением блюда.

Идентичный по байтам файл пропускается в пределах одной области загрузки. Область состоит из формата импорта и идентификаторов заведений. Переименование файла не влияет на его SHA-256, а один файл можно загрузить в другое заведение. По каждой паре `venue_id + external_receipt_id` загрузчик ожидает полный чек в одном файле. У всех его строк должны совпадать время покупки и значение `service_minutes`, включая пропуски. При совпадении метаданных и набора позиций с учётом числа повторений чек считается уже сохранённым. Изменённый или частичный чек вызывает конфликт и откат всей загрузки. Две одинаковые строки в новом чеке сохраняются как две позиции с разными внутренними ID. Для файлов из других систем внешний идентификатор чека должен быть уникальным в рамках заведения. Если источник повторно использует номера, адаптеру потребуется составной идентификатор, например из номера кассы, даты и номера чека.

## Новое заведение

Зарегистрируйте заведение через слой доступа. Пример добавляет самостоятельный буфет. Если заведение относится к кампусам, передайте их идентификаторы через `campus_ids`.

```python
from sqlalchemy.orm import Session

from core.database.connection import initialize_database, make_engine
from core.database.repository import add_venue

engine = make_engine()
initialize_database(engine)
with Session(engine) as session, session.begin():
    venue = add_venue(session, name="Буфет в библиотеке", venue_type="buffet")
    print(venue.id)
```

Подготовьте CSV в следующем формате.

```csv
receipt_id,datetime,dish,quantity,unit_price_rub,service_minutes
K-0001,2026-11-30 12:15:00,Чай,2,45.00,
```

Столбец `service_minutes` можно опустить. Время покупки записывается в местном времени в формате `YYYY-MM-DD HH:MM:SS`. Разделитель дробной части — точка. Цены принимаются с точностью до двух знаков после точки, время обслуживания — до трёх. Подставьте в команду ID, который вернул `add_venue`.

```bash
python -m scripts.import_dataset --standard-csv data/raw/library_sales.csv --venue-id 4
```

## Интерфейсы repository.py

Все функции принимают открытую SQLAlchemy `Session` первым аргументом. Добавление и обновление записей следует вызывать внутри `session.begin()`. Функции возвращают ORM-объекты, кроме `get_sales_dataframe`.

| Функция | Результат или действие |
|---|---|
| `get_universities(session)` | Список университетов |
| `get_campuses(session, university_id)` | Кампусы университета |
| `get_campus_venues(session, campus_id)` | Заведения кампуса |
| `get_venue(session, venue_id)` | Заведение или `None` |
| `get_venues(session, venue_ids=None)` | Список всех или выбранных заведений |
| `add_venue(session, *, name, venue_type, ownership_type="unknown", campus_ids=())` | Создаёт заведение и связи с кампусами |
| `get_menu(session, venue_id)` | Позиции меню заведения |
| `get_menu_item(session, dish_id)` | Позиция меню или `None` |
| `get_receipts(session, *, venue_ids=None, start=None, end=None)` | Чеки с фильтрами по заведениям и времени покупки |
| `get_receipt_items(session, *, venue_ids=None, start=None, end=None)` | Позиции чеков с теми же фильтрами |
| `get_production(session, *, venue_ids=None, start=None, end=None)` | Производство и списания с фильтрами по заведениям и датам |
| `get_dish_substitutes(session, dish_id)` | Позиции меню, которыми можно заменить указанное блюдо |
| `update_venue_settings(session, venue_id, **changes)` | Обновляет название, тип, собственность, адрес, пропускную способность, часы работы и флаги заведения |
| `update_menu_item_settings(session, dish_id, **changes)` | Обновляет `batch_size`, `batch_unit`, `cooking_minutes`, `unit_cost_rub` и `current_price_rub` |
| `get_sales_dataframe(session, *, venue_ids=None, start=None, end=None)` | Объединённая таблица продаж в Pandas |
| `get_import_batches(session, file_hashes)` | Метаданные импортов с заданными SHA-256 |

Временной интервал полуоткрытый, `start <= время < end`. Для продаж передавайте местные `datetime` без часового пояса, для производства — значения `date`. Значение `None` оставляет соответствующий фильтр открытым. Пустой список `venue_ids` возвращает пустую выборку.

Столбцы DataFrame идут в следующем порядке.

```text
venue_id, venue_name, receipt_id, datetime, dish_id, dish, category, quantity, unit_price_rub, service_minutes
```

Одна строка соответствует позиции чека. `receipt_id` — внутренний `receipts.id`, уникальный по всей базе. Внешний номер доступен как `Receipt.external_receipt_id`. Число чеков в выборке позиций можно получить через `frame["receipt_id"].nunique()`. Денежные значения в DataFrame представлены как `Decimal`.

## Ограничения учебных данных

- Набор синтетический. Продажи охватывают 15 рабочих дней с 9 по 27 ноября 2026 года. Учебный горизонт прогноза в исходном описании — с 30 ноября по 4 декабря 2026 года.
- Названия университета и кампуса демонстрационные. Местное время покупок сохраняется без преобразования часового пояса. Время обслуживания столовой — приблизительная оценка, а для кафе оно отсутствует.
- Начальная цена справочника берётся из последней по времени продажи в исходном файле. При совпадении времени используется последняя строка файла. Это историческая цена, актуальность которой требуется подтвердить отдельно. Себестоимость справочника для столовой берётся из последней записи производства. При дальнейшем импорте уже заданные цены и себестоимость справочника сохраняются.
- Категории — внутренняя классификация известных блюд. Неизвестные категории, пропускная способность, часы работы, параметры приготовления и размеры партий остаются `NULL`. Для кафе сведения о производстве и себестоимости отсутствуют.

## Консоль разработчика

Из корня проекта запустите `python -m scripts.cli`. Для отдельной базы укажите `python -m scripts.cli --db data/processed/other.sqlite3`. Консоль открывает готовую базу и предлагает выбрать кампус и заведение. Пустое поле выбора заведения означает все заведения кампуса, пустая граница периода оставляет её открытой. Конечная дата в форме истории включается целиком. Введите `:назад` в любой форме для возврата в главное меню. База записывает изменения настроек после ввода `да` в форме подтверждения.

Для прогноза относительной нагрузки задайте положительную пропускную способность через пункт 9. Часы работы можно сохранить в той же форме. Неустановленные часы выводятся как неподтверждённые. В таблицах знак «—» обозначает отсутствующее или неопределённое значение.

## Аналитические функции

Модули принимают открытую `Session` и возвращают данные, пригодные для вывода в любом интерфейсе. `venue_ids=None` выбирает все зарегистрированные заведения. Для продаж, чеков, потока и замен диапазон задаётся местными `datetime` без часового пояса. Начало включается, конец исключается. Для производства границы задаются календарными `date`. `weekday` принимает числа от 0 до 6, начиная с понедельника.

| Функция | Параметры и результат |
|---|---|
| `analytics.calculate_metrics(session, *, venue_ids=None, start=None, end=None)` | `SalesMetrics` с итогами по чекам, товарам, выручке и обслуживанию |
| `analytics.venue_statistics(session, *, venue_ids=None, start=None, end=None)` | Те же показатели по заведениям в DataFrame |
| `analytics.dish_sales(session, *, venue_ids=None, start=None, end=None, sort_by="units_sold")` | DataFrame по блюдам с сортировкой по `units_sold` или `revenue` |
| `analytics.production_statistics(session, *, venue_ids=None, start=None, end=None, group_by="venue")` | DataFrame с группировкой `venue`, `dish`, `date` или `weekday` и флагом `has_data` |
| `traffic.traffic_series(session, *, venue_ids=None, start=None, end=None, interval_minutes=15, observed_dates=None)` | DataFrame с границами интервалов и числом чеков |
| `traffic.traffic_heatmap(session, *, venue_ids=None, start=None, end=None, interval_minutes=15, observed_dates=None)` | DataFrame со средними по дням недели и времени суток и числом наблюдаемых дней |
| `traffic.find_peak_intervals(session, *, venue_ids=None, start=None, end=None, interval_minutes=15, weekday=None, day=None, observed_dates=None)` | Список `PeakInterval`. `day` даёт максимум за дату, `weekday` — максимум по среднему профилю, без них берётся максимальный фактический интервал |
| `traffic.analyze_traffic_lag(session, source_venue_id, target_venue_id, *, start=None, end=None, interval_minutes=15, max_lag_minutes=60, observed_dates=None)` | `TrafficLag` с таблицей коэффициентов и размеров выборок, обнаруженным лагом, пиками и разницей времени пиков |
| `substitutes.analyze_substitutes(session, *, venue_ids=None, start=None, end=None, interval_minutes=15, lag_minutes=None, sort_by="correlation", observed_dates=None)` | DataFrame направленных пар, в котором оба заведения входят в выборку. Сортировка по `correlation`, `lag_correlation` или `units_sold` |
| `forecast.forecast_load(session, venue_id, forecast_date, start_time, end_time, *, observed_dates=None)` | `LoadForecast` или `ForecastError` с указанием заведения и причины |
| `forecast.compare_load(session, forecast_date, start_time, end_time, *, venue_ids=None, observed_dates=None)` | `ForecastComparison` со списком прогнозов по возрастанию нагрузки и словарём ошибок по ID |
| `forecast.forecast_series(session, forecast_date, start_time, end_time, *, venue_ids=None, interval_minutes=15, observed_dates=None)` | `ForecastComparison` с прогнозами по коротким интервалам от точного времени начала |
| `forecast.backtest_forecast(session, *, venue_ids=None, train_start=date(2026, 11, 9), train_end=date(2026, 11, 21), test_start=date(2026, 11, 23), test_end=date(2026, 11, 28), start_time=None, end_time=None, observed_dates=None)` | `BacktestResult` с DataFrame `daily` и `mae`. Даты окончания периодов исключаются. Без границ времени проверяются целые сутки |

### Чеки, деньги и списания

Чек считается один раз по внутреннему идентификатору. Среднее время обслуживания считается по чекам с известной длительностью, количество таких чеков возвращается отдельно. Число чеков служит приближённым показателем покупательского потока.

- Выручка равна сумме `quantity × unit_price_rub` по историческим ценам. Средний чек равен выручке, делённой на число чеков.
- Средневзвешенная цена блюда равна выручке блюда, делённой на число проданных единиц. Денежные результаты сохраняются в `Decimal`. Консоль округляет их для показа.
- Доля списаний равна `sum(written_off_portions) / sum(prepared_portions)`. Она не определена при нулевом объёме приготовления. В консоли доля выводится в процентах.
- Себестоимость приготовления и списаний — суммы произведений исторической себестоимости порции на приготовленные и списанные порции соответственно. Если записей нет, `has_data=False` и показатели отсутствуют.

### Покрытие, пики и корреляции

Для учебных продаж используются 15 рабочих дней с 9 по 27 ноября 2026 года. Привязка к заведению определяется по SHA-256 исходного CSV и области его импорта. Для остальных источников по умолчанию датой наблюдения считается дата с зарегистрированным чеком. Это приближение предполагает покрытие целых суток на таких датах. Чтобы передать точные даты, укажите `observed_dates={venue_id: {date(...), ...}}`. Для указанного заведения этот набор заменяет автоматическое определение. Пустой набор означает отсутствие наблюдений.

Историческая сетка привязана к полуночи. Поддерживаются интервалы 5, 10, 15, 30 и 60 минут. Граничные интервалы исторического ряда обрезаются по выбранному периоду. В тепловые карты и корреляции входят только полные интервалы, что сохраняет сравнимость длительностей. На известных датах пустые интервалы имеют нулевое число чеков. На неизвестных датах интервалы отсутствуют.

Перелив оценивается корреляцией Пирсона между потоком исходного заведения в момент `t` и потоком целевого в `t + lag`. Пары формируются внутри одних суток и только по общим наблюдениям. Для постоянных рядов или менее трёх пар коэффициент отсутствует. Положительный лаг выделяется, если смещение с максимальной положительной корреляцией ненулевое. При равных коэффициентах выбирается меньшее смещение. Разница пиков — время максимума усреднённого профиля целевого заведения минус время максимума усреднённого профиля исходного, по общим датам. Она рассчитывается отдельно от лага.

Заместители берутся из `dish_substitutes`. Для них сравниваются чеки исходного заведения и порции конкретного альтернативного блюда. Разница цены считается как цена заменителя минус исходная цена. `lag_minutes=None` использует найденный лаг пары заведений. Явный лаг должен быть кратен интервалу. Низкая интенсивность включает значения до первого квартиля, высокая — от третьего квартиля. Если границы совпали, высокая группа включает только значения строго выше границы, поэтому выборки не пересекаются. Для обеих групп возвращаются средние продажи и число пар интервалов.

Корреляция и лаг описывают совместную динамику. По ним нельзя установить, переходили ли конкретные покупатели в другое заведение или заменяли ли они одно блюдо другим. Большое число общих интервалов без продаж и общий дневной ритм могут усиливать корреляцию.

### Прогноз нагрузки и проверка

Прогноз использует среднее число уникальных чеков по всем наблюдаемым датам того же дня недели, строго раньше целевой даты. Местное время начала и конца применяется с исходной точностью. Отсутствие исторических дней возвращается как ошибка. В динамике последний неполный интервал получает вместимость по своей реальной длительности.

- Вместимость равна `capacity_per_hour × duration_minutes / 60`.
- Нагрузка равна `expected_receipts / interval_capacity`. Пороги включительно составляют 50%, 75% и 100%. После 100% выводится статус перегрузки.
- Свободный резерв равен `max(0, interval_capacity − expected_receipts)`, перегрузка — `max(0, expected_receipts − interval_capacity)`.

Сравнение показывает только вычисленные прогнозы и отдельно возвращает ошибки по остальным заведениям. Проверяются известные границы часов работы, включая расписание с закрытием после полуночи. Прогнозируемый интервал задаётся в рамках одной календарной даты. Статус неподтверждённых часов означает, что доступность заведения нужно уточнить. Пропускная способность задаётся в заказах в час. Нагрузка является исторической оценкой на основе чеков и не измеряет очередь или занятость столиков.

Проверка по умолчанию строит профиль на 9–20 ноября и сравнивает его с фактом 23–27 ноября. Данные контрольной недели исключены из обучения. Каждый факт и прогноз относятся к одному и тому же временному интервалу. MAE — среднее значение `abs(actual_receipts − expected_receipts)` по дням с прогнозом. Результат содержит число наблюдаемых и оценённых дней. Пропускная способность для проверки точности не нужна.

### Примеры вызовов из будущего интерфейса

В примере `st` и значения из полей формы предоставляет будущий Streamlit-интерфейс.

```python
from dataclasses import asdict
from datetime import date, datetime, time

from sqlalchemy.orm import Session

from core import analytics, forecast, substitutes, traffic
from core.database.connection import make_engine

history = dict(start=datetime(2026, 11, 9), end=datetime(2026, 11, 28))
filters = dict(venue_ids=selected_venue_ids, **history)
day = date(2026, 12, 4)
start, end = time(12, 40), time(13, 20)

with Session(make_engine()) as session:
    st.write(asdict(analytics.calculate_metrics(session, **filters)))
    st.dataframe(analytics.venue_statistics(session, **filters))
    st.dataframe(analytics.dish_sales(session, **filters, sort_by="revenue"))
    st.dataframe(analytics.production_statistics(
        session, venue_ids=selected_venue_ids, start=date(2026, 11, 9),
        end=date(2026, 11, 28), group_by="weekday",
    ))

    st.dataframe(traffic.traffic_series(session, **filters))
    heat = traffic.traffic_heatmap(session, **filters)
    st.dataframe(heat.loc[heat.venue_id == source_id].pivot(
        index="weekday", columns="interval_start_time", values="mean_receipt_count",
    ))
    st.write([asdict(row) for row in traffic.find_peak_intervals(session, **filters)])
    lag = traffic.analyze_traffic_lag(session, source_id, target_id, **history)
    st.dataframe(lag.correlations)
    st.dataframe(substitutes.analyze_substitutes(session, **filters, lag_minutes=15))

    try:
        st.write(asdict(forecast.forecast_load(session, source_id, day, start, end)))
    except forecast.ForecastError as error:
        st.warning(str(error))
    comparison = forecast.compare_load(session, day, start, end, venue_ids=selected_venue_ids)
    st.dataframe([asdict(row) for row in comparison.forecasts])
    for message in comparison.errors.values():
        st.warning(message)
    dynamics = forecast.forecast_series(session, day, start, end, venue_ids=selected_venue_ids)
    st.dataframe([asdict(row) for row in dynamics.forecasts])
    backtest = forecast.backtest_forecast(session, venue_ids=selected_venue_ids)
    st.dataframe(backtest.daily)
    st.dataframe(backtest.mae)
```

## Производство и рекомендации

В консоли используются пункты 12–18.

| Пункт | Действие |
|---|---|
| 12 | Прогноз спроса по блюду и дате |
| 13 | Подбор партий и сравнение с базовым производством по одному блюду |
| 14 | Производственный план на выбранный день |
| 15 | Проверка производственного алгоритма на учебном датасете |
| 16 | Нагрузка и альтернативы для выбранного временного диапазона |
| 17 | Недельный план для выбранного кампуса |
| 18 | Экспорт недельного плана в новый CSV с UTF-8 BOM для Excel |

Размер партии, единицу партии и время приготовления задают через пункт 9, действие 2. Цена и себестоимость редактируются через действие 3. Последняя подтверждённая настройка сохраняется в SQLite. При проверке производства можно передать демонстрационный размер партии на один запуск без записи в базу. Для прогноза нагрузки действуют настройки пропускной способности и часов работы из того же пункта 9.

### Интерфейсы этапа 3

`observed_dates` имеет тот же смысл, что в аналитике. Для недельного плана обе календарные границы включаются. Для дневных интервалов конец времени исключается. `campus_id` можно опустить, если в базе ровно один кампус. `venue_ids` ограничивает выбор внутри кампуса, включая набор альтернатив.

| Функция | Возвращаемые данные |
|---|---|
| `production.forecast_dish_demand(session, dish_id, forecast_date, *, method="max", safety_stock=0, observed_dates=None)` | `DishDemand` с числом дней, минимумом, максимумом, средним, целевым объёмом и признаками полной распродажи |
| `production.choose_batches(expected_demand, target_demand, batch_size, price, unit_cost, *, allowed_shortage=0, reserved_portions=0)` | `BatchPlan` с целочисленным числом партий и денежными результатами |
| `production.optimize_production(session, dish_id, forecast_date, *, method="max", safety_stock=0, allowed_shortage=0, reserved_portions=0, baseline_production=None, observed_dates=None)` | `ProductionPlan` с базовым и новым сценарием, разницами и объяснением |
| `production.generate_production_plan(session, forecast_date, *, venue_ids=None, method="max", safety_stock=0, allowed_shortage=0, observed_dates=None)` | DataFrame по блюдам с планами или причинами недоступности |
| `production.backtest_production(session, *, venue_ids=None, train_start=date(2026, 11, 9), train_end=date(2026, 11, 21), test_start=date(2026, 11, 23), test_end=date(2026, 11, 28), batch_sizes=None, method="max", safety_stock=0, allowed_shortage=0, observed_dates=None)` | `ProductionBacktest` с таблицами `daily` и `summary`. `batch_sizes` отображает ID блюда в целочисленный размер партии, границы окончания периодов исключаются |
| `production.production_plan_record(plan)` | Словарь полей базового и рекомендуемого сценариев для таблиц |
| `recommendations.generate_load_recommendations(session, day, start_time, end_time, *, campus_id=None, venue_ids=None, interval_minutes=15, acceptance_rate=Decimal("0.5"), observed_dates=None, production_plans=None)` | Список `LoadRecommendation`. `production_plans` связывает ID блюда с дневным производственным планом для отдельного сценария списаний |
| `recommendations.recommendation_record(rec)` | Словарь полей рекомендации и доступной условной оценки |
| `recommendations.generate_weekly_recommendations(session, start_date, end_date, *, start_time, end_time, campus_id=None, venue_ids=None, interval_minutes=15, method="max", safety_stock=0, allowed_shortage=0, acceptance_rate=Decimal("0.5"), observed_dates=None)` | DataFrame с временными рекомендациями, дневным производством и причинами недоступности |
| `recommendations.export_weekly_recommendations(plan, path)` | Сохраняет CSV с BOM и возвращает путь. Существующий файл сохраняется, а операция сообщает об ошибке |
| `economics.production_economics(prepared, expected_demand, price, unit_cost)` | `ProductionEconomics` с продажами, списаниями, дефицитом, выручкой и себестоимостью |
| `economics.estimate_transfer(source_expected, source_capacity, target_expected, target_capacity, *, acceptance_rate=Decimal("0.5"))` | `TransferEstimate` с превышением, резервом и условным объёмом перенаправления |
| `economics.estimate_revenue_impact(transfer, source_expected, *, eligible_receipts, total_receipts, source_price, target_price)` | `RevenueImpact` либо отсутствие оценки |
| `economics.estimate_waste_impact(prepared, baseline_demand, substitutions, *, unit_cost=None)` | `WasteImpact` при фиксированном объёме производства |

Прогноз нагрузки переиспользует `forecast.compare_load` и `forecast.forecast_series`. Для рекомендаций `forecast_series` получает `allow_partial_hours=True` и возвращает только полные для заведения интервалы работы, если выбранный диапазон захватывает закрытое время. По умолчанию `forecast_series` требует доступности на весь диапазон.

### Спрос, партии и проверка производства

История сопоставляется по ID блюда, дню недели и дате строго до прогноза. Порции считаются по `quantity`. День с нулём продаж включается, если положительное приготовление подтверждает доступность блюда. У кафе дни без продаж конкретного блюда по умолчанию исключаются. День полной распродажи фиксируется при положительном приготовлении, продажах не меньше приготовленного и нулевых списаниях. Ограничение такого показателя в том, что при исчерпании блюда реальные покупки могли бы оказаться выше зарегистрированных.

`expected_demand` равен среднему продаж. `target_demand` равен максимуму или среднему продаж плюс страховой запас. Оба значения при необходимости повышаются до количества зарезервированных порций. Заказы могут уже входить в оценку спроса, поэтому их объём используется как нижняя граница. Базовое округление даёт `ceil(target_demand / batch_size)` партий. Из целочисленных вариантов до этого количества выбирается план с максимальным финансовым результатом. Допустимый объём составляет не менее `max(reserved_portions, target_demand − allowed_shortage)`. При равенстве выигрывает меньший дефицит, затем меньшие списания.

Для каждого сценария `sold = min(prepared, expected)`, `waste = max(0, prepared − expected)` и `shortage = max(0, expected − prepared)`. Выручка равна `sold × price`, себестоимость выпуска — `prepared × unit_cost`, а стоимость списаний — `waste × unit_cost`. Финансовый результат равен выручке минус себестоимость выпуска. Он не включает постоянные расходы и прочие издержки. Списания входят в затраты на выпуск, поэтому стоимость списаний учитывается отдельно как аналитический показатель и повторно из результата не вычитается.

База сравнения — указанный пользователем объём или историческое среднее приготовленного за тот же день недели. Прогнозные сценарии используют одинаковый ожидаемый спрос и цены меню. Цена меню при первоначальном импорте берётся из последней наблюдаемой продажи и может требовать подтверждения. Вместимость оборудования и длительность приготовления в расчёте партий не участвуют.

При проверке 9–20 ноября обучающие продажи, цены и себестоимость определяют рекомендуемый объём. Для 23–27 ноября измеренные продажи и списания выводятся отдельно. Продажи нового плана ограничены исторически проданными порциями. Условная выручка оценивается по взвешенной исторической цене дня, новые затраты — по себестоимости порции этого дня. Данные проверочной недели применяются только на этапе оценки. В сводные суммы входят дни, где доступны оба сценария. Исторические продажи могут недооценивать фактический спрос, поэтому результаты являются условной проверкой при наблюдавшемся спросе.

### Балансировка и условная экономика

Каждый проблемный интервал оценивается отдельно. Нагрузка свыше 75% вызывает предупреждение, свыше 100% — рекомендацию разгрузки. Альтернатива выбирается среди активных заведений кампуса с нагрузкой до 75% в том же интервале. Подтверждённые часы работы имеют приоритет, затем выбирается меньшая нагрузка. Для неизвестных часов выводится предупреждение. При наличии направленных связей выводятся блюда-заместители и текущие цены обоих блюд.

Верхняя оценка перераспределения — минимум перегрузки исходного заведения и свободного резерва альтернативы. Объём после учёта согласия равен этой оценке, умноженной на коэффициент согласия. Значение 0,5 — демонстрационное допущение. Для оценки выручки выбирается одна пара блюд с известными ценами и наибольшим числом подходящих исторических покупок. Подходящая покупка состоит из одной строки чека с одной порцией исходного блюда. Прогнозируемая доля таких чеков ограничивает количество замен. Выручка исходной точки уменьшается на стоимость заменённых покупок, выручка альтернативы увеличивается на стоимость заменителей. Для расчёта изменения выручки кампуса складываются именно эти две разницы.

Если есть дневной план выпуска исходного блюда, влияние перенаправления на его списания рассчитывается при фиксированном выпуске и пониженном спросе. Этот сценарий отделён от экономического сравнения производственных планов. Выручка и списания выводятся как оценки отдельных рекомендаций без суммирования в гарантированный недельный эффект. Данные о списаниях альтернативы появляются только при наличии отдельной основы для расчёта; текущий сценарий оценивает списания исходного блюда. План не назначает заведения конкретным людям, а расчёт потока по чекам не гарантирует уменьшения очереди.

### Пример вызовов из будущего интерфейса

```python
from dataclasses import asdict
from datetime import date, time

from sqlalchemy.orm import Session

from core import production, recommendations
from core.database.connection import make_engine

day = date(2026, 12, 4)
with Session(make_engine()) as session:
    demand = production.forecast_dish_demand(session, selected_dish_id, day, safety_stock=2)
    st.write(asdict(demand))
    try:
        plan = production.optimize_production(session, selected_dish_id, day, allowed_shortage=1)
        st.write(production.production_plan_record(plan))
    except production.ProductionError as error:
        st.warning(str(error))

    st.dataframe(production.generate_production_plan(session, day, venue_ids=selected_venue_ids))
    check = production.backtest_production(session, venue_ids=selected_venue_ids, batch_sizes=demo_batch_sizes)
    st.dataframe(check.daily)
    rows = recommendations.generate_load_recommendations(
        session, day, time(12, 40), time(13, 20), campus_id=selected_campus_id,
    )
    st.dataframe([recommendations.recommendation_record(row) for row in rows])
    weekly = recommendations.generate_weekly_recommendations(
        session, date(2026, 11, 30), day, campus_id=selected_campus_id,
        start_time=time(11), end_time=time(15),
    )
    st.dataframe(weekly)
```
