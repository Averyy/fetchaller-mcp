"""A packaged food as fetchaller reports it, whichever source answered."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

# A label is complete when it gives these, plus a serving size and calories.
MACROS = ("Fat", "Carbohydrate", "Protein")

# The words labels and sites print for the three macros, onto the names above.
_MACRO_WORDS = {
    "fat": "Fat", "total fat": "Fat", "lipides": "Fat", "lipide": "Fat", "total lipides": "Fat",
    "carbohydrate": "Carbohydrate", "carbohydrates": "Carbohydrate", "total carbohydrate": "Carbohydrate",
    "total carbohydrates": "Carbohydrate", "carbs": "Carbohydrate", "glucides": "Carbohydrate", "glucide": "Carbohydrate",
    "protein": "Protein", "proteins": "Protein", "protéines": "Protein", "protéine": "Protein", "proteines": "Protein",
}


# English label wording, reduced to its letters, digits and "+" ("Dietary Fiber" -> "dietaryfiber"), onto the one
# name a Canadian label uses. French words are not here: on a French-only label the row keeps the label's word.
_ALIASES = {
    "Fat": ("fat", "fats"),
    "Saturated fat": ("saturated", "saturatedfat", "saturatedfats", "saturatedfattyacids", "satfat", "satfats"),
    "Trans fat": ("trans", "transfat", "transfats", "transfattyacids", "+trans", "+transfat"),
    "Saturated + Trans fat": ("saturated+trans", "saturated+transfat", "saturated+transfats", "saturatedandtrans",
                              "saturatedandtransfat", "saturatedfat+transfat", "saturatedfatandtransfat", "sat+trans",
                              "sat+transfat"),
    "Polyunsaturated fat": ("polyunsaturated", "polyunsaturatedfat", "polyunsaturatedfats",
                            "polyunsaturatedfattyacids"),
    "Monounsaturated fat": ("monounsaturated", "monounsaturatedfat", "monounsaturatedfats",
                            "monounsaturatedfattyacids"),
    "Omega-3": ("omega3", "omega3fat", "omega3fats", "omega3fattyacid", "omega3fattyacids", "omega3polyunsaturated",
                "omega3polyunsaturatedfat", "omega3polyunsaturatedfats"),
    "Omega-6": ("omega6", "omega6fat", "omega6fats", "omega6fattyacid", "omega6fattyacids", "omega6polyunsaturated",
                "omega6polyunsaturatedfat", "omega6polyunsaturatedfats"),
    "Cholesterol": ("cholesterol",),
    "Sodium": ("sodium",),
    "Potassium": ("potassium",),
    "Carbohydrate": ("carbohydrate", "carbohydrates", "carbs", "carb"),
    "Fibre": ("fibre", "fiber", "fibers"),
    "Soluble fibre": ("solublefibre", "solublefiber"),
    "Insoluble fibre": ("insolublefibre", "insolublefiber"),
    "Sugars": ("sugars", "sugar"),
    "Added sugars": ("addedsugars", "addedsugar", "includesaddedsugars"),
    "Sugar alcohols": ("sugaralcohols", "sugaralcohol", "polyols"),
    "Starch": ("starch",),
    "Protein": ("protein", "proteins"),
    "Calcium": ("calcium",),
    "Iron": ("iron",),
    "Vitamin A": ("vitamina",),
    "Vitamin C": ("vitaminc",),
    "Vitamin D": ("vitamind",),
    "Vitamin E": ("vitamine",),
    "Vitamin K": ("vitamink",),
    "Thiamine": ("thiamine", "thiamin", "vitaminb1"),
    "Riboflavin": ("riboflavin", "vitaminb2"),
    "Niacin": ("niacin", "vitaminb3"),
    "Vitamin B6": ("vitaminb6", "pyridoxine"),
    "Folate": ("folate", "vitaminb9"),
    "Vitamin B12": ("vitaminb12", "cobalamin"),
    "Pantothenate": ("pantothenate", "pantothenicacid", "vitaminb5"),
    "Biotin": ("biotin",),
    "Choline": ("choline",),
    "Magnesium": ("magnesium",),
    "Zinc": ("zinc",),
    "Phosphorus": ("phosphorus",),
    "Selenium": ("selenium",),
    "Copper": ("copper",),
    "Manganese": ("manganese",),
    "Chromium": ("chromium",),
    "Molybdenum": ("molybdenum",),
    "Iodide": ("iodide", "iodine"),
    "Chloride": ("chloride",),
}
_CANONICAL = {alias: name for name, aliases in _ALIASES.items() for alias in aliases}
# Aliases a French label prints too, letter for letter ("Trans", "+ Trans", "Polyols"): on a French-only label they
# are the label's French word and keep it, as every other row there does.
_SHARED_WITH_FRENCH = frozenset({"trans", "+trans", "polyols"})
_ROW = re.compile(r"^(?P<prefix>\s*(?:↳\s*)?)(?P<base>.*?)(?P<suffix>\s*\(.*\))?\s*$", re.S)


def _alias_key(text: str) -> str:
    return re.sub(r"[^a-z0-9+]", "", text.lower().replace("&", "+"))


def _canonical_base(base: str, *, french: bool = False) -> str | None:
    key = _alias_key(base.rstrip(": "))
    for candidate in (key, key.removeprefix("total"), key.removeprefix("dietary"), key.removeprefix("totaldietary")):
        if candidate in _CANONICAL:
            return None if french and candidate in _SHARED_WITH_FRENCH else _CANONICAL[candidate]
    return None


def _base(name: str) -> str:
    return " ".join(_ROW.match(name or "")["base"].split())


def french_label(nutrients: list[Nutrient]) -> bool:
    """Whether a label is French only: it names a macro, and names every macro in French alone ("Lipides"; never
    "Fat", nor a pair such as "Total Fat / Lipides")."""
    macros = [_base(n.name) for n in nutrients if macro_of(n.name)]
    return bool(macros) and not any(_canonical_base(part) for base in macros for part in (base, *base.split(" / ")))


def canonical_nutrient(name: str, *, french: bool = False) -> str:
    """The one name a Canadian label gives a nutrient, whatever the site wrote ("Dietary Fiber" -> "Fibre",
    "Total Sugars" -> "Sugars", "Vitamin k" -> "Vitamin K"). A leading "↳ " and a trailing parenthesised note a
    reader adds are kept; an English / French pair takes the English half's name; a French or unknown name is
    kept as the label words it, its case fixed ("SODIUM" -> "Sodium"). On a French-only label (``french``, see
    ``french_label``) a word French shares with English ("Trans") is the label's French word and is kept too."""
    found = _ROW.match(name or "")
    prefix, base, suffix = found["prefix"], " ".join(found["base"].split()), found["suffix"] or ""
    canonical = _canonical_base(base, french=french)
    if canonical is None and " / " in base:
        canonical = _canonical_base(base.split(" / ", 1)[0])
    if canonical is None:
        canonical = base
        if vitamin := re.fullmatch(r"(?i)vitamin\s+([a-z])(\d*)(.*)", canonical):
            canonical = f"Vitamin {vitamin[1].upper()}{vitamin[2]}{vitamin[3]}"
        elif canonical.isupper() and len(canonical) > 4:
            canonical = canonical.capitalize()
        canonical = canonical[:1].upper() + canonical[1:]
    return f"{prefix}{canonical}{suffix}"


def macro_of(name: str) -> str | None:
    """The MACROS name a label row stands for ("Total Fat / Lipides" -> "Fat"), or None."""
    canonical = _canonical_base(_ROW.match(name or "")["base"])
    if canonical in MACROS:
        return canonical
    text = " ".join(name.lstrip("↳ ").lower().split())
    for part in (text, *(p.strip() for p in text.split("/"))):
        part = part.split("(")[0].strip()
        if part in _MACRO_WORDS:
            return _MACRO_WORDS[part]
    return None


def missing_macros(nutrients: list[Nutrient]) -> list[str]:
    """MACROS the label gives no amount for, whether its row is absent or empty."""
    present = {macro_of(n.name) for n in nutrients if n.amount is not None}
    return [m for m in MACROS if m not in present]


def serving_has_unit(serving: str | None) -> bool:
    """A serving that says how much: a unit or a quantity word ("1 cup", "28 g", "2 slices"), not a bare "1"."""
    return bool(serving) and re.search(r"[^\W\d_]", serving) is not None


def label_is_complete(serving: str | None, calories: float | None, nutrients: list[Nutrient]) -> bool:
    return serving_has_unit(serving) and calories is not None and not missing_macros(nutrients)


@dataclass(frozen=True)
class Nutrient:
    name: str
    amount: float | None  # None: the source gives no value; never zero-filled
    unit: str
    percent_dv: float | None


@dataclass
class FoodRecord:
    upc: str  # 12-digit UPC-A; an EAN-13 or GTIN-14 that is not one keeps its length
    gtin14: str
    name: str
    brand: str | None
    size: str | None
    serving_size: str | None
    serving_grams: float | None
    calories: float | None
    nutrients: list[Nutrient]
    ingredients: str | None
    allergens_text: str | None
    source: str
    source_ids: dict[str, str]
    fetched_via: str
    label_complete: bool
    notes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # One name per nutrient whichever site answered (a French-only label keeps its words), and no label is
        # complete without a serving that says how much.
        french = french_label(self.nutrients)
        self.nutrients = [n if (name := canonical_nutrient(n.name, french=french)) == n.name else replace(n, name=name)
                          for n in self.nutrients]
        if self.label_complete and not serving_has_unit(self.serving_size):
            self.label_complete = False

    def nutrient(self, name: str) -> Nutrient | None:
        return next((n for n in self.nutrients if n.name == name), None)


def fmt_number(value: float) -> str:
    """140.0 -> "140", 0.40 -> "0.4"."""
    if value == int(value):
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")
