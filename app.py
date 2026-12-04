import os
from pathlib import Path

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.config import DATASET_DIR, DATABASE_PATH, ROOT_DIR
from core.database import repository as repo
from core.database.connection import DATABASE_SCHEMA_VERSION, initialize_database, make_engine
from core.importer import import_demo
from scripts.setup_demo import configure_demo
from views import operator, student
from views.platform import render as render_platform


@st.cache_resource
def database(path, schema_version):
    # Include the schema version in the cache key so deployments rerun migrations.
    engine = make_engine(path)
    initialize_database(engine)
    with Session(engine) as session:
        empty = not repo.get_universities(session)
    if empty:
        import_demo(engine, DATASET_DIR)
        configure_demo(engine)
    return engine


def main():
    st.set_page_config(page_title="FoodFlow", page_icon="🍴", layout="wide")
    css = (ROOT_DIR / "assets" / "foodflow.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
    st.markdown('<div class="brand"><span aria-hidden="true">🍴︎</span> FoodFlow</div>', unsafe_allow_html=True)
    st.caption("Роли доступны в демонстрационном режиме без защищённого доступа. Исходный датасет синтетический.")
    role_column, campus_column = st.columns(2)
    role = role_column.selectbox("Демонстрационная роль", [
        "Студент", "Администратор точки питания", "Администратор платформы",
    ])
    try:
        path = Path(os.getenv("FOODFLOW_DB", str(DATABASE_PATH))).expanduser()
        with st.spinner("Подключаем SQLite и загружаем данные…"):
            engine = database(ROOT_DIR / path, DATABASE_SCHEMA_VERSION)
        with Session(engine) as session:
            campuses = {
                campus.id: f"{campus.name} · {university.name}"
                for university in repo.get_universities(session)
                for campus in repo.get_campuses(session, university.id)
            }
            if not campuses:
                st.info("В базе пока нет кампусов.")
                return
            campus_id = campus_column.selectbox("Кампус", campuses, format_func=campuses.__getitem__)
            venues = repo.get_campus_venues(session, campus_id)
            if role == "Студент":
                student.render(engine, session, campus_id, venues)
            elif role == "Администратор точки питания":
                operator.render(engine, session, campus_id, venues)
            else:
                render_platform(engine, session, campus_id, campuses, venues)
    except (LookupError, ValueError) as error:
        st.error(str(error))
    except SQLAlchemyError:
        st.error("Не удалось выполнить операцию с SQLite. Повторите попытку.")
    except OSError:
        st.error("Не удалось открыть необходимые файлы FoodFlow.")


if __name__ == "__main__":
    main()

