# 前端 MVP —— Next.js

一句话输入 -> 选风格 -> 轮询生成状态 -> 预览/下载视频。对接后端 `backend/` 的 3 个接口。

## 目录结构

```
frontend/
  app/
    layout.tsx       根布局
    page.tsx          主页面：文案输入 + 风格选择 + 生成按钮 + 结果展示
    globals.css        全局样式（深色主题，移动端优先，对应"H5"场景）
  components/
    StyleSelector.tsx   风格选择卡片列表
    VideoResult.tsx      生成结果展示（视频预览+下载+质检提示）
  next.config.js        配置了 /api/* 和 /storage/* 的反向代理转发到后端
```

## 快速开始

```bash
cd frontend
npm install
# 如果后端不在 localhost:8000，设置环境变量指向实际后端地址
# export NEXT_PUBLIC_API_BASE=http://your-backend-host:8000
npm run dev
```

打开 `http://localhost:3000` 即可使用。页面是移动端优先的单栏布局（对应你说的"H5"场景），桌面浏览器打开也能正常使用。

## 对接的后端接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/styles` | 获取风格列表，渲染风格选择卡片 |
| POST | `/api/generate` | 提交 `{text, style_id}`，返回 `task_id` |
| GET | `/api/tasks/{task_id}` | 轮询任务状态，`done`后`video_url`字段是视频地址 |

## 后续可以直接加的功能（MVP暂未做，不影响跑通）

- 登录/用户体系、生成次数限制（商业化必需，当前完全开放无限制）
- 历史记录列表（当前生成完刷新页面就看不到了，任务状态只在内存）
- 风格卡片的视觉预览图（当前只有文字描述，没有缩略图/示例视频）
- 多场景分段预览（当前只能看最终合成的完整视频，不能单独预览某一段）
