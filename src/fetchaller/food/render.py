"""Compact markdown for a FoodRecord. A value the source does not give prints "-"."""

from __future__ import annotations

from .models import FoodRecord, Nutrient, fmt_number, missing_macros, serving_has_unit

_SOURCE_LABELS = {
    "sobeys": "Sobeys",
    "iga": "IGA",
    "safeway": "Safeway",
    "thrifty": "Thrifty Foods",
    "freshco": "FreshCo",
    "foodland": "Foodland",
    "loblaw": "Loblaw",
    "saveon": "Save-On-Foods",
    "kellogg": "Kellogg's",
    "urbanfare": "Urban Fare",
    "pricesmart": "PriceSmart Foods",
    "qualityfoods": "Quality Foods",
    "shoprite": "ShopRite",
    "kroger": "Kroger",
    "fredmeyer": "Fred Meyer",
    "harristeeter": "Harris Teeter",
    "ralphs": "Ralphs",
    "kingsoopers": "King Soopers",
    "stopandshop": "Stop & Shop",
    "giantfood": "Giant Food",
    "foodlion": "Food Lion",
    "hannaford": "Hannaford",
    "giantco": "The GIANT Company",
    "costco": "Costco.ca",
    "bulkbarn": "Bulk Barn",
}


def _amount(n: Nutrient) -> str:
    if n.amount is None:
        return "-"
    return f"{fmt_number(n.amount)} {n.unit}".strip()


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{fmt_number(value)}%"


def render_record(record: FoodRecord, tried: str | None = None) -> str:
    source = _SOURCE_LABELS.get(record.source, record.source)
    ids = record.source_ids
    where = ", ".join(
        f"{label} {ids[key]}" for key, label in (("banner", "banner"), ("storeId", "store"), ("articleNumber", "article"))
        if key in ids
    )
    lines = [f"# {record.name}", ""]
    if record.upc:
        lines.append(f"- **UPC:** {record.upc} (GTIN-14 {record.gtin14})")
    if record.brand:
        lines.append(f"- **Brand:** {record.brand}")
    lines.append(f"- **Size:** {record.size or '-'}")
    lines.append(f"- **Serving size:** {record.serving_size or '-'}")
    grams = record.serving_grams
    lines.append(f"- **Serving weight:** {f'{fmt_number(grams)} g' if grams is not None else '-'}")
    lines.append(f"- **Calories:** {fmt_number(record.calories) if record.calories is not None else '-'}")
    if record.label_complete:
        lines.append("- **Label complete:** yes")
    else:
        missing = [name for name, value in (("serving size", record.serving_size), ("calories", record.calories))
                   if value is None]
        missing += [m.lower() for m in missing_macros(record.nutrients)]
        reasons = [f"{', '.join(missing)} not given"] if missing else []
        if record.serving_size and not serving_has_unit(record.serving_size):
            reasons.append("serving size has no unit")
        lines.append(f"- **Label complete:** no ({'; '.join(reasons)})" if reasons else "- **Label complete:** no")
    lines.append(f"- **Source:** {source}" + (f" ({where})" if where else ""))
    if record_id := (
        ids.get("objectID")
        or ids.get("code")
        or ids.get("sku")
        or ids.get("smartlabel_id")
        or ids.get("kroger_id")
        or ids.get("prodId")
    ):
        lines.append(f"- **Record:** {record_id}")
    lines.append(f"- **Fetched via:** {record.fetched_via}")
    if tried:
        lines.append(f"- **Sources tried:** {tried}")

    lines += ["", "## Ingredients", "", record.ingredients or f"{source} gives no ingredients for this item."]
    if record.allergens_text:
        allergens = record.allergens_text
    else:
        allergens = "no Contains or May contain statement in the source data" + (
            "; read the ingredients." if record.ingredients else "."
        )
    lines += ["", f"**Allergens:** {allergens}"]

    lines += ["", "## Nutrition Facts", ""]
    known = record.calories is not None or any(
        n.amount is not None or n.percent_dv is not None for n in record.nutrients
    )
    if known:
        if record.serving_size:
            per = (
                f"{record.serving_size}. "
                if record.serving_size.lower().startswith(("per ", "pour "))
                else f"Per {record.serving_size}. "
            )
        else:
            per = "Serving size not given. "
        lines += [per + '"-" means the source gives no value.', ""]
        lines += ["| Nutrient | Amount | % Daily Value |", "| --- | --- | --- |"]
        calories = fmt_number(record.calories) if record.calories is not None else "-"
        lines.append(f"| Calories | {calories} | - |")
        lines += [f"| {n.name} | {_amount(n)} | {_percent(n.percent_dv)} |" for n in record.nutrients]
    else:
        lines.append(f"{source} gives no Nutrition Facts for this item.")

    said = set(lines)  # a note the body already prints ("<source> gives no ingredients ...") is not repeated
    if notes := [note for note in record.notes if note not in said]:
        lines += ["", "## Notes", ""] + [f"- {note}" for note in notes]
    return "\n".join(lines) + "\n"
