from enum import Enum
from dataclasses import dataclass
from typing import Optional

class PropertyType(Enum):
    APARTMENT = 'apartment'
    COMMERCIAL = 'commercial'
    LAND = 'land'
    GARAGE = 'garage'
    PARKING = 'parking'
    UNKNOWN = 'unknown'

@dataclass
class PropertyFeatures:
    prop_type: PropertyType
    area: float
    material: Optional[str] = None
    land_category: Optional[str] = None
    has_electricity: Optional[bool] = None

