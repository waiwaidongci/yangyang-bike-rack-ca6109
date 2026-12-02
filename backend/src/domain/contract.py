"""Input contract for 社区自行车停放架改造布点."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-bike-rack-ca'
TITLE = '社区自行车停放架改造布点'
METHOD = '列联表对应分析（CA）'
TEAM = '海杏街道慢行巡查组的三人停车点维护班'
WORKFLOW = '巡查员按尺寸记录不同架型的停放计数，并量各点可用侧向空间。仅按当天满位数换架会重复热销架型，车架和车体尺寸有不同组合，小巷空间还可能挡住建议架型。'
DOWNSTREAM = '交接架型与尺寸的低维对应图和相对点位匹配度，再按走道净宽、多点公平和当班试装预算生成点位卡。'
RESOURCE = 'rack-size-counts'
SAMPLE_FILE = 'haixing-bike-rack-pilot-w39.json'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    site: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    rack_type: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    bike_size: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    survey: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    visits: int = Field(ge=0, le=500)
    available_width_cm: int = Field(ge=40, le=300)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    dimensions: int = Field(2, ge=1, le=2)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
