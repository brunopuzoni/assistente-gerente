"""Valores e datas como o gerente e a cliente leem."""

from datetime import datetime


def format_brl(cents: int) -> str:
    reais = f"{cents // 100:,}".replace(",", ".")
    return f"R$ {reais},{cents % 100:02d}"


def format_dt(dt: datetime) -> str:
    return f"{dt:%d/%m/%Y %H:%M}"
