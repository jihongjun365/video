"""
运营管理端 · 任务 / 重跑 / 删除

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
import os

from fastapi import BackgroundTasks, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    db,
)
from .core import (
    PAGE_SIZE,
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
    fmt_time,
)


@admin_app.get("/tasks", response_class=HTMLResponse)
def tasks_page(request: Request, status: str = Query(""), page: int = Query(1, ge=1),
               notice: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    notice_html = ""
    if notice == "talking_head":
        notice_html = (
            '<div class="err">真人口播任务不支持重跑：它的输入是用户上传的原片（可能已被删除），'
            "没有可复用的文案。请让用户在「真人口播」页重新上传生成。</div>"
        )
    offset = (page - 1) * PAGE_SIZE
    rows, total = db.admin_list_tasks(PAGE_SIZE, offset, status.strip())
    def task_row(t):
        tid = e(t["task_id"])
        can_rerun = bool(t.get("text") and t.get("style_id")) and t.get("style_id") != "talking_head"
        rerun = (
            f"<form method='post' action='/admin/tasks/{tid}/rerun'>"
            f"<button class='ghost small' type='submit'>重跑</button></form>"
            if can_rerun else "<span class='note'>不可重跑</span>"
        )
        delete = (
            f"<form method='post' action='/admin/tasks/{tid}/delete' "
            f"onsubmit='return confirm(\"确认删除该任务记录及其视频文件？不可恢复\")'>"
            f"<button class='danger small' type='submit'>删除</button></form>"
        )
        return (
            f"<tr><td class='mono'>{tid}</td><td>{e(t.get('email') or '-')}</td>"
            f"<td>{e(t.get('style_id') or '-')}</td>"
            f"<td><span class='pill {e(t['status'])}'>{e(t['status'])}</span></td>"
            f"<td>{e(t.get('tts_provider') or '-')}</td>"
            f"<td class='mono'>{e((t.get('error') or '')[:70])}</td>"
            f"<td>{fmt_time(t.get('updated_at'))}</td>"
            f"<td class='actions'>{rerun}{delete}</td></tr>"
        )

    body_rows = "".join(task_row(t) for t in rows) or (
        "<tr><td colspan='8' class='note'>暂无任务</td></tr>"
    )
    options = "".join(
        f'<option value="{v}" {"selected" if status == v else ""}>{v or "全部"}</option>'
        for v in ("", "queued", "running", "done", "failed")
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>生成任务</h1><div class="sub">共 {total} 条，按更新时间倒序</div>
{notice_html}
<div class="row"><form class="inline" method="get" action="/admin/tasks">
<select name="status">{options}</select><button type="submit">筛选</button></form>
<a class="export" href="/admin/export/tasks.csv?status={e(status)}">导出 CSV</a></div>
<table><thead><tr><th>任务</th><th>用户</th><th>风格</th><th>状态</th><th>配音</th><th>错误</th><th>更新时间</th><th>操作</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页</div>
"""
    return _page("任务", body, admin, "tasks")


@admin_app.post("/tasks/{task_id}/rerun")
async def rerun_task(request: Request, task_id: str, background: BackgroundTasks):
    """
    重跑任务：用原任务的文案/风格/模式新建一条任务并异步执行。
    不扣用户额度（运营操作），因此 run_pipeline 的 user_id 传 None ——
    否则失败时会触发退款，反而凭空给用户加额度。
    """
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    import uuid as _uuid

    from .. import pipeline  # 延迟导入，避免与 main 的导入顺序耦合（拆分后 . 指 app.admin，需 ..）

    source = db.get_generation_task(task_id) or {}
    if not source.get("text") or not source.get("style_id"):
        print(f"[admin] 重跑失败：任务 {task_id} 缺少文案/风格", flush=True)
        return _redirect("/admin/tasks")
    if source["style_id"] == "talking_head":
        # 真人口播任务没有「文案/风格」可复用：它的输入是用户上传的原片，而原片可能已被用户删掉。
        # 以前这里会照样新建一条文案任务，然后必失败（"未注册的风格: talking_head"），
        # 白占一次队列还让运营以为是系统坏了 —— 直接拒绝并说明原因。
        print(f"[admin] 拒绝重跑真人口播任务 {task_id}（input 是用户原片，不是文案）", flush=True)
        return _redirect("/admin/tasks?notice=talking_head")

    new_id = _uuid.uuid4().hex[:12]
    db.create_task_state(new_id)
    db.record_generation_task(
        new_id, source.get("user_id"), source["text"], source["style_id"],
        mode_id=source.get("mode_id"), template_id=source.get("template_id"), credits_used=0,
    )
    background.add_task(
        pipeline.run_pipeline,
        new_id, source["text"], source["style_id"], None,
        None, None, 1.0, None, source.get("mode_id"), source.get("template_id"),
    )
    _audit(admin, "rerun_task", task_id, f"新任务 {new_id}")
    print(f"[admin] 重跑任务 {task_id} -> {new_id}", flush=True)
    return _redirect("/admin/tasks")


@admin_app.post("/tasks/{task_id}/delete")
def delete_task(request: Request, task_id: str):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    removed = db.delete_task(task_id)
    if removed:
        video_path = removed.get("video_path")
        if video_path:
            try:
                if os.path.isdir(video_path):
                    import shutil

                    shutil.rmtree(video_path, ignore_errors=True)
                elif os.path.exists(video_path):
                    os.remove(video_path)
            except OSError as exc:
                print(f"[admin] 删除视频文件失败 {video_path}: {exc}", flush=True)
        _audit(admin, "delete_task", task_id, video_path or "")
    return _redirect("/admin/tasks")
