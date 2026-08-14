from pydantic import BaseModel


class ProvinceReport(BaseModel):
    slug: str | None = None
    province: str
    markdown: str
    created_at: str | None = None
    file_path: str | None = None
