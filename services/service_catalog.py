"""Service and promotion category catalogs."""

SERVICE_CATEGORIES = (
    ("Animal Interaction", "Animal Interaction"),
    ("Guided Tours", "Guided Tours"),
    ("Educational Activities", "Educational Activities"),
    ("Recreational Activities", "Recreational Activities"),
    ("Special Experiences", "Special Experiences"),
)

SERVICE_CATEGORY_VALUES = tuple(value for value, _ in SERVICE_CATEGORIES)

PROMOTION_CATEGORIES = (
    ("Animal Interaction", "Animal Interaction"),
    ("Guided Tours", "Guided Tours"),
    ("Educational Activities", "Educational Activities"),
    ("Recreational Activities", "Recreational Activities"),
    ("Special Experiences", "Special Experiences"),
    ("Valid For All", "Valid For All"),
)

PROMOTION_CATEGORY_VALUES = tuple(value for value, _ in PROMOTION_CATEGORIES)
SERVICE_STATUSES = ("Active", "Coming Soon")
