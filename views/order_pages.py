import streamlit as st
from sqlalchemy.orm import Session

from core import orders
from core.database import repository as repo
from core.database.models import OrderStatus
from views.common import STATUSES, number

TRANSITIONS = {
    OrderStatus.PENDING: {"Подтвердить": orders.confirm_order, "Отменить": orders.cancel_order},
    OrderStatus.CONFIRMED: {"Выдать": orders.complete_order, "Отменить": orders.cancel_order},
}


def show_orders(engine, session, *, venue_id=None, customer=None):
    st.header("Предзаказы")
    entries = orders.get_orders(
        session, venue_ids=None if venue_id is None else [venue_id], customer_name=customer,
    )
    if not entries:
        st.info("Предзаказов пока нет.")
    for order in entries:
        dish = repo.get_menu_item(session, order.menu_item_id)
        venue = repo.get_venue(session, order.venue_id)
        with st.container(border=True):
            st.write(f"**№{order.id} · {dish.name} · {venue.name}**")
            at = f"{order.pickup_time:%H:%M}" if order.pickup_time else ""
            st.write(f"{order.pickup_date:%d.%m.%Y} {at} · порций {order.quantity} · "
                     f"{number(order.total_price_rub, ' ₽')} · {STATUSES[order.status]}")
            if venue_id is not None:
                for label, transition in TRANSITIONS.get(order.status, {}).items():
                    if st.button(label, key=f"order_{order.id}_{label}"):
                        with Session(engine) as write, write.begin():
                            transition(write, order.id)
                        st.rerun()

