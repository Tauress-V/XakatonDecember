from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import streamlit as st
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core import balancing
from core.adapters.common import SALES_COLUMNS
from core.database import repository as repo
from core.database.models import CampusVenue, DataSource
from core.importer import import_standard
from views.common import VENUE_TYPES, table

SOURCE_NAMES = {
    "cafeteria_sales": "Продажи столовой", "cafe_sales": "Продажи кафе",
    "cafeteria_production": "Производство столовой", "menu_mapping": "Связи блюд-заместителей",
    "standard_sales": "Продажи в едином формате",
}

def render(engine, session, campus_id, campuses, venues):
    st.title("Администратор платформы")
    if notice := st.session_state.pop("foodflow_import_notice", None):
        st.success(notice)
    if notice := st.session_state.pop("foodflow_venue_removed", None):
        st.success(notice)
    st.subheader("Университеты и кампусы")
    table(pd.DataFrame([
        {"university": university.name, "campus": campus.name}
        for university in repo.get_universities(session)
        for campus in repo.get_campuses(session, university.id)
    ]), {"university": "Университет", "campus": "Кампус"})
    st.subheader("Подключённые заведения")
    table(pd.DataFrame([
        {"name": venue.name, "type": VENUE_TYPES[venue.type], "active": "Да" if venue.is_active else "Нет"}
        for venue in venues
    ]), {"name": "Название", "type": "Тип", "active": "Действует"})
    with st.expander("Добавить заведение"):
        with st.form("new_venue"):
            name = st.text_input("Название")
            kind = st.selectbox("Тип заведения", VENUE_TYPES, format_func=VENUE_TYPES.__getitem__)
            selected = st.multiselect("Связать с кампусами", campuses, default=[campus_id],
                                      format_func=campuses.__getitem__)
            if st.form_submit_button("Добавить"):
                with Session(engine) as write, write.begin():
                    repo.add_venue(write, name=name, venue_type=kind, campus_ids=selected or [campus_id])
                st.rerun()
    if venues:
        with st.expander("Удалить заведение"):
            choices = {venue.id: venue for venue in venues}
            venue_id = st.selectbox(
                "Заведение для удаления", choices, index=None,
                format_func=lambda key: f"{choices[key].name} · №{key}",
                key=f"remove_venue_{campus_id}", placeholder="Выберите заведение",
            )
            if st.button("Удалить заведение", disabled=venue_id is None, icon=":material/delete:"):
                confirm_venue_removal(engine, venue_id, choices[venue_id].name)
    with st.expander("Связать существующее заведение с кампусами"):
        all_venues = {venue.id: venue.name for venue in repo.get_venues(session)}
        if all_venues:
            linked = st.selectbox("Заведение для подключения", all_venues, format_func=all_venues.__getitem__)
            current = set(session.scalars(select(CampusVenue.campus_id).where(CampusVenue.venue_id == linked)))
            available = {key: value for key, value in campuses.items() if key not in current}
            targets = st.multiselect("Добавить в кампусы", available, format_func=available.__getitem__)
            if st.button("Сохранить связи", disabled=not targets):
                with Session(engine) as write, write.begin():
                    write.execute(insert(CampusVenue).on_conflict_do_nothing(), [
                        {"campus_id": target, "venue_id": linked} for target in targets
                    ])
                st.rerun()
    st.subheader("Параметры балансировки")
    reserve, hourly = balancing.get_settings(session, campus_id)
    with st.form(f"balance_settings_{campus_id}"):
        new_reserve = st.number_input("Страховой резерв, %", 0.0, 100.0, float(reserve * 100), step=0.1)
        limit = st.number_input("Часовой потолок рекомендаций кампуса", min_value=0, value=hourly)
        if st.form_submit_button("Сохранить параметры"):
            with Session(engine) as write, write.begin():
                balancing.save_settings(write, campus_id, Decimal(str(new_reserve)) / 100, limit)
            st.success("Параметры сохранены.")
    st.subheader("Источники данных")
    venue_names = {venue.id: venue.name for venue in venues}
    sources = session.scalars(select(DataSource).where(DataSource.venue_id.in_(venue_names)).order_by(DataSource.id))
    table(pd.DataFrame([
        {"name": SOURCE_NAMES.get(source.name, source.name), "venue": venue_names[source.venue_id],
         "type": source.source_type.upper(), "updated": source.last_import_at}
        for source in sources
    ]), {"venue": "Заведение", "name": "Источник", "type": "Формат", "updated": "Последний импорт, UTC"})
    if venue_names:
        with st.expander("Импорт продаж из CSV"):
            upload_sales(engine, venue_names)


@st.dialog("Удалить заведение?")
def confirm_venue_removal(engine, venue_id, venue_name):
    st.text(venue_name)
    st.warning("Заведение исчезнет из всех кампусов и перестанет участвовать в рекомендациях. "
               "История продаж и предзаказов сохранится.")
    with st.container(horizontal=True):
        cancel = st.button("Отмена")
        confirm = st.button("Подтвердить удаление", type="primary")
    if cancel:
        st.rerun()
    if confirm:
        try:
            with Session(engine) as write, write.begin():
                repo.archive_venue(write, venue_id)
        except (LookupError, ValueError) as error:
            st.error(str(error))
        except SQLAlchemyError:
            st.error("Не удалось удалить заведение. Повторите попытку.")
        else:
            st.session_state["foodflow_venue_removed"] = f"Заведение «{venue_name}» удалено из всех кампусов."
            st.rerun()


def upload_sales(engine, venue_names):
    venue_id = st.radio("Заведение для импорта", venue_names, index=None, format_func=venue_names.__getitem__)
    if venue_id is None:
        return
    with st.form(f"import_sales_{venue_id}"):
        st.caption("Обязательные поля CSV · " + ", ".join(SALES_COLUMNS))
        uploaded = st.file_uploader("CSV с историческими продажами", type=["csv"], max_upload_size=10)
        if st.form_submit_button("Импортировать продажи"):
            if uploaded is None:
                st.warning("Выберите CSV для импорта.")
                return
            try:
                with TemporaryDirectory() as directory:
                    path = Path(directory) / Path(uploaded.name).name
                    path.write_bytes(uploaded.getvalue())
                    result = import_standard(engine, path, venue_id)
            except (OSError, ValueError) as error:
                st.error(str(error))
            else:
                if result.skipped:
                    st.info("Этот файл уже импортирован для выбранного заведения.")
                else:
                    st.session_state["foodflow_import_notice"] = (
                        f"Импорт завершён. Новых чеков {result.receipts}, позиций {result.receipt_items}."
                    )
                    st.rerun()

