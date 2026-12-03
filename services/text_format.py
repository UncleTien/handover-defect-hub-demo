"""Number, share and money wording shared by the Team Data services (Vietnamese separators, no rounding surprises)."""
from decimal import Decimal


def percent(numerator: int, denominator: int) -> str | None:
    return f"{numerator / denominator:.0%}" if denominator > 0 else None


def with_share(numerator: int, denominator: int) -> str:
    share = percent(numerator, denominator)
    return f"{numerator:,}/{denominator:,}" + (f" ({share})" if share else "")


def money(value) -> str:
    return f"{Decimal(value):,.0f} VNĐ"


def money_short(value) -> str:
    """600300000 -> '600,3 triệu VNĐ' (Vietnamese decimal comma); smaller amounts in full."""
    value = Decimal(value)
    for unit, name in ((Decimal(10) ** 9, "tỷ"), (Decimal(10) ** 6, "triệu")):
        if abs(value) >= unit:
            text = f"{value / unit:,.1f}".rstrip("0").rstrip(".") if value / unit % 1 else f"{value / unit:,.0f}"
            return text.replace(",", "·").replace(".", ",").replace("·", ".") + f" {name} VNĐ"
    return f"{value:,.0f}".replace(",", ".") + " VNĐ"
