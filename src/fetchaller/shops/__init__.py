"""Site handlers for shops that are not grocers, one module per shop. ``food.page.load_sites`` imports every module
here whose name does not start with ``_``, as it does ``food/sites``, and each registers its ``SiteHandler``."""
