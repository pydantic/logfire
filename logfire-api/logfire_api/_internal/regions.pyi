from _typeshed import Incomplete
from typing import TypedDict

LOGFIRE_TOKEN_REGION_PATTERN: Incomplete

class _RegionData(TypedDict):
    base_url: str
    gcp_region: str

REGIONS: dict[str, _RegionData]
