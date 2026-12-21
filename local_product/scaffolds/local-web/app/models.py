"""Application tables.

Business models generated for this product belong here.  The single table
below is infrastructure only and keeps the initial scaffold runnable before
any product-specific model has been added.
"""
from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class AppSetting(Base):
    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(String(4000), default="")
