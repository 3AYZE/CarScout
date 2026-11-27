from __future__ import annotations
from abc import ABC, abstractmethod
from ..models import VehicleListing, SearchFilters

class ListingProvider(ABC):
    name = "base"
    @abstractmethod
    def search(self, filters: SearchFilters) -> list[VehicleListing]: ...
