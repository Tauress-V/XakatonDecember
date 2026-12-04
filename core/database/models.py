from datetime import date, datetime, time
from decimal import Decimal, localcontext
from enum import StrEnum

from sqlalchemy import (
    Boolean, CheckConstraint, Date, DateTime, Enum, ForeignKey, Index, Numeric,
    String, Time, UniqueConstraint, false, true,
)
from sqlalchemy.dialects.sqlite import JSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class University(Base):
    __tablename__ = "universities"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)


class Campus(Base):
    __tablename__ = "campuses"
    __table_args__ = (UniqueConstraint("university_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    university_id: Mapped[int] = mapped_column(ForeignKey("universities.id"))
    name: Mapped[str]
    address: Mapped[str | None]


class Venue(Base):
    __tablename__ = "venues"
    __table_args__ = (CheckConstraint("capacity_per_hour > 0"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    type: Mapped[str] = mapped_column(Enum(
        "cafeteria", "cafe", "buffet", "other",
        name="venue_type", create_constraint=True, validate_strings=True,
    ))
    ownership_type: Mapped[str] = mapped_column(Enum(
        "university", "private", "unknown",
        name="ownership_type", create_constraint=True, validate_strings=True,
    ), default="unknown", server_default="unknown")
    address: Mapped[str | None]
    capacity_per_hour: Mapped[int | None]
    opening_time: Mapped[time | None] = mapped_column(Time)
    closing_time: Mapped[time | None] = mapped_column(Time)
    supports_preorders: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    recommendations_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class CampusVenue(Base):
    __tablename__ = "campus_venues"

    campus_id: Mapped[int] = mapped_column(ForeignKey("campuses.id"), primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"), primary_key=True, index=True)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)


class MenuItem(Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        UniqueConstraint("venue_id", "name"),
        UniqueConstraint("venue_id", "external_id"),
        CheckConstraint("current_price_rub >= 0"),
        CheckConstraint("unit_cost_rub >= 0"),
        CheckConstraint("batch_size > 0"),
        CheckConstraint("cooking_minutes >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    external_id: Mapped[str | None]
    name: Mapped[str]
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    current_price_rub: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    unit_cost_rub: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    batch_size: Mapped[int | None]
    batch_unit: Mapped[str | None]
    cooking_minutes: Mapped[int | None]
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class LunchRecommendation(Base):
    __tablename__ = "lunch_recommendations"
    __table_args__ = (Index("ix_lunch_recommendations_slot", "slot"),)

    session_token: Mapped[str] = mapped_column(String(32), primary_key=True)
    slot: Mapped[datetime] = mapped_column(DateTime, primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"), primary_key=True)


class IssuedRecommendation(Base):
    __tablename__ = "issued_recommendations"
    __table_args__ = (
        Index("ix_issued_recommendations_campus_slot", "campus_id", "slot"),
        Index("ix_issued_recommendations_venue_slot", "venue_id", "slot"),
    )

    visitor_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    campus_id: Mapped[int] = mapped_column(ForeignKey("campuses.id"), primary_key=True)
    slot: Mapped[datetime] = mapped_column(DateTime, primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class RecommendationSettings(Base):
    __tablename__ = "recommendation_settings"
    __table_args__ = (
        CheckConstraint("safety_reserve >= 0 AND safety_reserve <= 1"),
        CheckConstraint("hourly_limit >= 0"),
    )

    campus_id: Mapped[int] = mapped_column(ForeignKey("campuses.id"), primary_key=True)
    safety_reserve: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    hourly_limit: Mapped[int]


class OrderStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("typeof(quantity) = 'integer' AND quantity > 0"),
        CheckConstraint("unit_price_rub >= 0"),
        CheckConstraint("length(trim(customer_name)) > 0"),
        Index("ix_orders_venue_pickup_status", "venue_id", "pickup_date", "status"),
        Index("ix_orders_dish_pickup_status", "menu_item_id", "pickup_date", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    menu_item_id: Mapped[int] = mapped_column(ForeignKey("menu_items.id"))
    customer_name: Mapped[str]
    quantity: Mapped[int]
    unit_price_rub: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    pickup_date: Mapped[date] = mapped_column(Date)
    pickup_time: Mapped[time | None] = mapped_column(Time)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[OrderStatus] = mapped_column(Enum(
        OrderStatus, name="order_status", native_enum=False, create_constraint=True,
        validate_strings=True, values_callable=lambda statuses: [status.value for status in statuses],
    ), default=OrderStatus.PENDING, server_default=OrderStatus.PENDING.value)

    @property
    def total_price_rub(self) -> Decimal:
        with localcontext() as context:
            context.prec = max(context.prec, 31)
            return self.unit_price_rub * self.quantity


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (
        UniqueConstraint("venue_id", "external_receipt_id"),
        Index("ix_receipts_venue_datetime", "venue_id", "datetime"),
        CheckConstraint("service_minutes >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    external_receipt_id: Mapped[str]
    datetime: Mapped[datetime] = mapped_column(DateTime, index=True)
    service_minutes: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))


class ReceiptItem(Base):
    __tablename__ = "receipt_items"
    __table_args__ = (
        CheckConstraint("quantity > 0"),
        CheckConstraint("unit_price_rub >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("receipts.id"), index=True)
    menu_item_id: Mapped[int] = mapped_column(ForeignKey("menu_items.id"), index=True)
    quantity: Mapped[int]
    unit_price_rub: Mapped[Decimal] = mapped_column(Numeric(12, 2))


class Production(Base):
    __tablename__ = "production"
    __table_args__ = (
        UniqueConstraint("menu_item_id", "date"),
        CheckConstraint("prepared_portions >= 0"),
        CheckConstraint("written_off_portions >= 0 AND written_off_portions <= prepared_portions"),
        CheckConstraint("unit_cost_rub >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    menu_item_id: Mapped[int] = mapped_column(ForeignKey("menu_items.id"))
    date: Mapped[date] = mapped_column(Date)
    writeoff_time: Mapped[time] = mapped_column(Time)
    prepared_portions: Mapped[int]
    written_off_portions: Mapped[int]
    unit_cost_rub: Mapped[Decimal] = mapped_column(Numeric(12, 2))


class DishSubstitute(Base):
    __tablename__ = "dish_substitutes"
    __table_args__ = (
        UniqueConstraint("dish_id", "substitute_dish_id"),
        CheckConstraint("dish_id <> substitute_dish_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    dish_id: Mapped[int] = mapped_column(ForeignKey("menu_items.id"))
    substitute_dish_id: Mapped[int] = mapped_column(ForeignKey("menu_items.id"))


class DataSource(Base):
    __tablename__ = "data_sources"
    __table_args__ = (UniqueConstraint("venue_id", "source_type", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    source_type: Mapped[str]
    name: Mapped[str]
    column_mapping: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    last_import_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportBatch(Base):
    __tablename__ = "import_batches"
    __table_args__ = (
        UniqueConstraint("scope", "file_hash"),
        CheckConstraint("rows_count >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_name: Mapped[str]
    scope: Mapped[str]
    file_hash: Mapped[str] = mapped_column(String(64))
    imported_at: Mapped[datetime] = mapped_column(DateTime)
    rows_count: Mapped[int]
