from pydantic import BaseModel


class ProvinceReport(BaseModel):
    slug: str | None = None
    province: str
    markdown: str
    created_at: str | None = None
    file_path: str | None = None
    # False when no report has been stored yet for the province (markdown is "").
    available: bool = True
    # True when a municipality assessment in the province is newer than the
    # stored report. The report is still served as-is; it is never rebuilt on read.
    stale: bool = False
    message: str | None = None
