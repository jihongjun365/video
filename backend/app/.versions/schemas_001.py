"""
Pydantic 请求/响应模型
"""
from pydantic import BaseModel
from typing import Optional, Literal


class GenerateRequest(BaseModel):
    text: str
    style_id: str = "card_host"
    voice: Optional[str] = None


class GenerateResponse(BaseModel):
    task_id: str


class TaskStatus(BaseModel):
    task_id: str
    status: Literal["pending", "running", "done", "failed"]
    video_url: Optional[str] = None
    error: Optional[str] = None
    qc: Optional[dict] = None
    is_real_tts: Optional[bool] = None
