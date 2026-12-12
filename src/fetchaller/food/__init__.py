"""Grocery sites: per-store readers (UPC, ingredients, Nutrition Facts) and the
shared plumbing a site client plugs into.

- ``_base``: ``SourceError``, deadline-aware pacing, ``log`` and the session registry
  (``close_all``, which the server's shutdown cleanup calls).
- ``label``: reading label values (numbers, serving grams, ingredients, allergens).
- ``models``/``render``: FoodRecord and its label markdown.
- ``product``: ``Offer`` and ``render_product`` (header, store-named price, label).
- ``listing``: ``Listing``/``ListingRow`` and ``render_listing`` (every row, next page).
- ``page``: ``SiteHandler`` registry (``SITES``/``register``) and ``get_grocery``,
  which ``fetch`` calls; each module in ``sites/`` registers one. See ``docs/food-sources.md``.
"""

from ._base import close_all

__all__ = ["close_all"]
