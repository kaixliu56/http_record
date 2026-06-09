# HTTP Request Recorder and Replay

一个本地 HTTP 请求录制与回放平台，用于接口调试、回归测试和本地开发环境验证。

## 功能

- 录制请求：输入名称、URL 和原始 HTTP 数据包，自动提取方法、Content-Type、Query、Headers、Body、标签、备注和创建时间
- 测试请求：根据原始 HTTP 数据包构造并发送单个请求，查看响应头和响应体
- 请求管理：列表、详情、编辑、删除、下载 JSON、上传导入 JSON
- 顺序回放：串行发送已保存请求，支持间隔、超时、可选重试
- 结果保存：回放结果写入 `data/replay_results.json`

## 运行

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

打开 `http://127.0.0.1:8000`。

录制页面中的 HTTP 数据包示例：

```http
POST /api/xxx/xxxxx HTTP/2
Host: www.example.com
Content-Type: application/json

{"name":"demo"}
```

## 测试

```bash
pytest
```
