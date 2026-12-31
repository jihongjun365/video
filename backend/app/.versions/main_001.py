"""
FastAPI 入口 —— 提供 3 个核心接口：
  GET  /api/styles          列出可选风格（前端渲染风格选择卡片）
  POST /api/generate        提交生成任务（文案+风格） -> 返回 task_id
  GET  /api/tasks/{task_id} 查询任务状态 -> running/done/failed + 视频下载地址

运行方式见 backend/README.md
"""
import os

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .schemas import GenerateRequest, GenerateResponse, TaskStatus
from . import pipeline
from .styles import list_styles

app = FastAPI(title="一句话生成口播视频 - MVP API")

# 开发阶段放开跨域，正式上线请改成你的前端域名白名单
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/storage", StaticFiles(directory=pipeline.STORAGE_DIR), name="storage")


@app.get("/api/styles")
def get_styles():
    return {"styles": list_styles()}


@app.post("/api/generate", response_model=GenerateResponse)
async def generate(req: GenerateRequest, background_tasks: BackgroundTasks):
    if not req.text or not req.text.strip():
        raise HTTPException(status_code=400, detail="文案不能为空")
    if len(req.text) > 600:
        raise HTTPException(status_code=400, detail="MVP版本暂限制文案长度<=600字，避免单条视频过长")

    task_id = pipeline.create_task()
    background_tasks.add_task(pipeline.run_pipeline, task_id, req.text, req.style_id, req.voice)
    return GenerateResponse(task_id=task_id)


@app.get("/api/tasks/{task_id}", response_model=TaskStatus)
def get_task(task_id: str):
    task = pipeline.TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    video_url = None
    if task.get("status") == "done" and task.get("video_path"):
        rel_path = os.path.relpath(task["video_path"], pipeline.STORAGE_DIR)
        video_url = f"/storage/{rel_path}"

    return TaskStatus(
        task_id=task_id,
        status=task["status"],
        video_url=video_url,
        error=task.get("error"),
        qc=task.get("qc"),
        is_real_tts=task.get("is_real_tts"),
    )


@app.get("/api/health")
def health():
    return {"ok": True}
