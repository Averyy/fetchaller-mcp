"""A grocery product page: name, brand, size, price, description, plus the label."""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import FoodRecord
from .render import render_record
from .words import visible


@dataclass
class Offer:
    price: str | None = None
    was_price: str | None = None  # only when the site gives one; never inferred
    unit_price: str | None = None
    store: str | None = None  # prices are per store: name it
    availability: str | None = None
    currency: str = "CAD"
    notes: list[str] = field(default_factory=list)


def _label_block(record: FoodRecord) -> list[str]:
    """render_record's body under its own heading, minus the header's name, UPC,
    brand and size (shown once above); a label value that differs is kept."""
    body = render_record(record).split("\n", 1)[1].strip("\n")
    out: list[str] = []
    for line in body.split("\n"):
        if line.startswith(("- **UPC:**", "- **Brand:**", "- **Size:**")):
            continue
        out.append(line)
    return out


def render_product(
    record: FoodRecord | None,
    *,
    url: str | None,
    name: str | None = None,
    brand: str | None = None,
    size: str | None = None,
    upc: str | None = None,
    ingredients: str | None = None,
    allergens: str | None = None,
    offer: Offer | None = None,
    description: str | None = None,
    details: dict[str, str] | None = None,
    extra_sections: dict[str, str] | None = None,
    source: str | None = None,
    label_unreadable: str | None = None,
    label_photo: str | None = None,
    priced: bool = True,
) -> str:
    """Header, store-named price, then the label (ingredients and nutrition
    come before the long prose, which a budget cut may remove).

    ``record`` is a full label. Without one, ``upc``, ``ingredients`` and
    ``allergens`` carry whatever the page gives; only what is missing is said
    to be missing. ``label_unreadable`` (why) is for a page whose label exists
    but could not be parsed: it is said so, never called absent. ``label_photo``
    (why) is for a page whose Nutrition Facts, if any, are only a picture: the
    label is said to be absent as text. ``priced=False``: the page sells
    nothing and says so in ``details``, so no Price section is drawn."""
    # Names lose the invisible characters some sites leave in them (U+200B), as listing cells do.
    title = visible(name or (record.name if record else None)) or "Product"
    page_brand, page_size = brand, size
    brand = visible(brand or (record.brand if record else None))
    size = visible(size or (record.size if record else None))
    upc = upc or (record.upc if record else None)
    lines = [f"# {title}", ""]
    lines.append(f"- **URL:** {url or '-'}")
    lines.append(f"- **Brand:** {brand or '-'}")
    lines.append(f"- **Size:** {size or '-'}")
    if upc:
        lines.append(f"- **UPC:** {upc}")
    for k, v in (details or {}).items():
        lines.append(f"- **{k}:** {v or '-'}")
    if priced:
        lines += ["", "## Price", ""]
        if offer is None or all(x is None for x in (offer.price, offer.was_price, offer.unit_price)):
            lines.append("The site gives no price for this item" + (f" at {offer.store}." if offer and offer.store else "."))
            if offer and (offer.store or offer.availability):
                lines.append(f"- **Store:** {offer.store or '-'}")
                lines.append(f"- **Availability:** {offer.availability or '-'}")
        else:
            lines.append(f"- **Price:** {offer.price} ({offer.currency})" if offer.price else "- **Price:** -")
            if offer.was_price:
                lines.append(f"- **Was:** {offer.was_price}")
            lines.append(f"- **Unit price:** {offer.unit_price or '-'}")
            lines.append(f"- **Store:** {offer.store or 'not named by the site; the price may vary by store'}")
            lines.append(f"- **Availability:** {offer.availability or '-'}")
        for n in offer.notes if offer else []:
            lines.append(f"- {n}")
    lines.append("")
    who = source or "The site"
    as_text = " as text" if label_photo else ""
    if record is not None:
        lines.append("## Label")
        lines.append("")
        if record.brand and page_brand and visible(record.brand) != visible(page_brand):
            lines.append(f"- **Brand on the label:** {visible(record.brand)}")
        if record.size and page_size and visible(record.size) != visible(page_size):
            lines.append(f"- **Size on the label:** {visible(record.size)}")
        lines += _label_block(record)
    else:  # every block ends with one blank line, as the price block does
        if ingredients:
            lines += ["## Ingredients", "", ingredients.strip(), ""]
            if allergens:
                lines += [f"**Allergens:** {allergens.strip()}", ""]
        elif allergens:
            lines += ["## Allergens", "", allergens.strip(), ""]
        if label_unreadable:
            lines += ["## Nutrition Facts", "", f"{who} gives a label for this item, but {label_unreadable}."]
        elif ingredients:
            why = f" ({label_photo})" if label_photo else ""
            lines += ["## Nutrition Facts", "", f"{who} gives no Nutrition Facts{as_text} for this item{why}."]
        else:
            why = "; ".join(x for x in (label_photo, allergens and "allergens above") if x)
            lines += [
                "## Ingredients and Nutrition Facts",
                "",
                f"{who} gives no ingredients or Nutrition Facts{as_text} for this item" + (f" ({why})." if why else "."),
            ]
    if description:
        lines += ["", "## Description", "", description.strip()]
    for heading, body in (extra_sections or {}).items():
        lines += ["", f"## {heading}", "", body.strip() or "-"]
    return "\n".join(lines).rstrip("\n") + "\n"
