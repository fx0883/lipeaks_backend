# Lipeaks Studio 新闻发布 API 调用文档

本文档用于指导通过 API 在 **Lipeaks Studio** 前端网站（[http://localhost:3000/news](http://localhost:3000/news)）发布并展示官方新闻公告。

---

## 1. 核心前置信息

| 配置项 | 值 / 说明 |
| :--- | :--- |
| **目标前台页面** | `http://localhost:3000/news` |
| **后端 API 基础路径 (本地)** | `http://localhost:8000/api/v1/` |
| **后端 API 基础路径 (生产)** | `https://api.lipeaks.cloud/api/v1/` |
| **租户 ID (Tenant ID)** | `100` (Header: `X-Tenant-ID: 100`) |
| **新闻分类 ID (Category ID)** | `126` (对应名称 `News`, Slug `news`) |
| **管理员发布账号** | `admin_100` |
| **管理员密码** | `admin_100` |

> [!IMPORTANT]
> **发布规则要点**：
> 1. 前台 `http://localhost:3000/news` 默认只展示绑定了 `category_slug=news` 且状态为 `status=published` 的文章。
> 2. 创建新闻时，必须传入 `"category_ids": [126]`，并设置 `"publish_now": true` 或 `"status": "published"`。
> 3. `admin_100` 属于租户管理员账号。在**登录接口**时**不能带** `X-Tenant-ID` 头；在**登录后调用 CMS 接口**时需携带 `Authorization: Bearer <token>` 与 `X-Tenant-ID: 100`。

---

## 2. API 串联调用流程

```mermaid
flowchart LR
    A["步骤 1: 登录获取 Token<br/>POST /api/v1/auth/login/"] --> B{"是否有本地图片?"}
    B -->|是| C["步骤 2: 上传封面图<br/>POST /api/v1/common/upload-image-with-thumbnail/"]
    B -->|否: 已有图片URL| D["步骤 3: 发布新闻<br/>POST /api/v1/cms/articles/"]
    C -->|获取 cover_image| D
    D --> E["步骤 4: 前端刷新验证<br/>http://localhost:3000/news"]
```

---

## 3. 详细接口规范

### 步骤 1：管理员登录认证 (获取 Token)

* **接口路径**：`POST /api/v1/auth/login/`
* **Content-Type**：`application/json`
* **Headers**：
  * 无需携带 `X-Tenant-ID`

#### 请求参数 (Body)
```json
{
  "username": "admin_100",
  "password": "admin_100"
}
```

#### 响应示例 (`200 OK`)
```json
{
  "success": true,
  "code": 2000,
  "message": "登录成功",
  "data": {
    "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6...",
    "user": {
      "id": 8,
      "username": "admin_100",
      "tenant_id": 100,
      "is_admin": true
    }
  }
}
```
> **串联处理**：获取 `data.token`，后文记为 `<ACCESS_TOKEN>`。

---

### 步骤 2：上传新闻封面图片（可选）

如已有外部图片链接（如 Unsplash、图床等），可跳过此步直接使用外部链接。

* **接口路径**：`POST /api/v1/common/upload-image-with-thumbnail/`
* **Content-Type**：`multipart/form-data`
* **Headers**：
  * `Authorization`: `Bearer <ACCESS_TOKEN>`
  * `X-Tenant-ID`: `100`

#### 请求参数 (Form-Data)
* `file`: 图片二进制文件 (支持 JPG, PNG, WEBP, GIF，大小 <= 20MB)

#### 响应示例 (`200 OK`)
```json
{
  "success": true,
  "code": 2000,
  "message": "图片上传成功",
  "data": {
    "url": "media/uploads/100/3e9188a1-d702-4f3b-8cf9-1bfcf8281358.jpg",
    "filename": "3e9188a1-d702-4f3b-8cf9-1bfcf8281358.jpg",
    "thumbnail_url": "media/uploads/100/3e9188a1-d702-4f3b-8cf9-1bfcf8281358_thumb_small.jpg"
  }
}
```
> **串联处理**：提取 `data.url` 作为下一步的 `cover_image`。

---

### 步骤 3：创建并立即发布新闻（核心）

* **接口路径**：`POST /api/v1/cms/articles/`
* **Content-Type**：`application/json`
* **Headers**：
  * `Authorization`: `Bearer <ACCESS_TOKEN>`
  * `X-Tenant-ID`: `100`

#### 请求参数 (Body)

```json
{
  "title": "新闻标题（例：LiPeaks Studio 2026 技术路线图发布）",
  "category_ids": [126],
  "excerpt": "文章摘要，将在 http://localhost:3000/news 列表卡片上展示...",
  "content": "# 新闻正文标题\n\n正文采用 Markdown 格式编写，支持标题、列表、代码块与图片...",
  "content_type": "markdown",
  "cover_image": "https://images.unsplash.com/photo-1555066931-4365d14bab8c?w=800&auto=format&fit=crop&q=80",
  "status": "published",
  "publish_now": true,
  "visibility": "public",
  "allow_comment": true,
  "is_featured": false,
  "is_pinned": false
}
```

#### 参数说明表

| 字段名 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `title` | string | 是 | - | 新闻主标题，前台卡片最多显示两行 |
| `category_ids` | array[int] | 是 | - | **必须包含 `[126]`**，对应 `News` 分类 |
| `excerpt` | string | 否 | `""` | 摘要内容，前台新闻列表卡片展示 3 行截断 |
| `content` | string | 否 | `""` | 新闻正文内容（Markdown 或 HTML 文本） |
| `content_type`| string | 否 | `"markdown"` | 正文格式：`"markdown"` / `"html"` / `"plain"` |
| `cover_image` | string | 否 | `""` | 封面图地址（支持网络图片完整 URL 或上传接口返回路径） |
| `status` | string | 否 | `"draft"` | 文章状态，发布传 `"published"` |
| `publish_now` | boolean | 否 | `false` | **建议设为 `true`**，系统自动填充发布时间为当前时间 |
| `visibility` | string | 否 | `"public"` | 可见性：`"public"` (公开) / `"private"` (私有) |
| `allow_comment`| boolean| 否 | `true` | 是否允许评论 |
| `is_pinned` | boolean| 否 | `false` | 是否置顶 |

#### 响应示例 (`201 Created`)
```json
{
  "success": true,
  "code": 2000,
  "message": "操作成功",
  "data": {
    "id": 10348,
    "title": "新闻标题（例：LiPeaks Studio 2026 技术路线图发布）",
    "content": "# 新闻正文标题...",
    "content_type": "markdown",
    "excerpt": "文章摘要...",
    "status": "published",
    "cover_image": "https://images.unsplash.com/photo-1555066931-4365d14bab8c?w=800&auto=format&fit=crop&q=80",
    "visibility": "public",
    "allow_comment": true
  }
}
```

---

### 步骤 4：验证新闻列表（与前台一致）

* **接口路径**：`GET /api/v1/cms/articles/?category_slug=news&status=published&page=1&page_size=6`
* **Headers**：
  * `X-Tenant-ID`: `100`

---

## 4. 可直接复制运行的自动化脚本

### 方案 A：Shell / cURL 脚本 (`publish_news.sh`)

```bash
#!/usr/bin/env bash
set -e

BASE_URL="http://localhost:8000"

echo "[1/2] 正在以 admin_100 登录..."
LOGIN_RESP=$(curl -s -X POST "${BASE_URL}/api/v1/auth/login/" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "admin_100",
    "password": "admin_100"
  }')

TOKEN=$(echo "${LOGIN_RESP}" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')

if [ -z "${TOKEN}" ]; then
  echo "登录失败: ${LOGIN_RESP}"
  exit 1
fi

echo "登录成功！获取到 Token: ${TOKEN:0:25}..."

echo "[2/2] 正在发布新闻文章..."
PUBLISH_RESP=$(curl -s -X POST "${BASE_URL}/api/v1/cms/articles/" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "X-Tenant-ID: 100" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "LiPeaks Studio 官方新功能上线公告",
    "category_ids": [126],
    "excerpt": "LiPeaks Studio 带来新一轮产品迭代，涵盖跨平台性能调优与更轻盈的交互体验。",
    "content": "## 新功能一览\n\n1. 统一许可证绑定引擎升级\n2. 全新轻量化 News 展示模块\n3. 离线验证安全性增强",
    "content_type": "markdown",
    "cover_image": "https://images.unsplash.com/photo-1555066931-4365d14bab8c?w=800&auto=format&fit=crop&q=80",
    "status": "published",
    "publish_now": true,
    "visibility": "public"
  }')

echo "发布完成！接口响应："
echo "${PUBLISH_RESP}"
echo "请刷新访问 http://localhost:3000/news 查看最新新闻！"
```

---

### 方案 B：Python 自动化发布脚本 (`publish_news.py`)

```python
#!/usr/bin/env python3
import requests

BASE_URL = "http://localhost:8000"
TENANT_ID = "100"

def publish_news():
    # 1. 登录
    print("正在登录 admin_100...")
    login_res = requests.post(f"{BASE_URL}/api/v1/auth/login/", json={
        "username": "admin_100",
        "password": "admin_100"
    })
    login_data = login_res.json()
    if not login_data.get("success"):
        raise RuntimeError(f"登录失败: {login_data}")
    
    token = login_data["data"]["token"]
    print("登录成功！")

    headers = {
        "Authorization": f"Bearer {token}",
        "X-Tenant-ID": TENANT_ID,
        "Content-Type": "application/json"
    }

    # 2. 如果需要上传本地图片，取消下方注释：
    # with open("cover.jpg", "rb") as f:
    #     upload_res = requests.post(
    #         f"{BASE_URL}/api/v1/common/upload-image-with-thumbnail/",
    #         headers={"Authorization": f"Bearer {token}", "X-Tenant-ID": TENANT_ID},
    #         files={"file": f}
    #     )
    #     cover_url = upload_res.json()["data"]["url"]

    # 3. 发布新闻
    payload = {
        "title": "LiPeaks Studio 2026 全新技术架构发布",
        "category_ids": [126],  # 126 为 News 分类
        "excerpt": "LiPeaks Studio 正式发布 2026 年度技术路线图，全面升级多租户架构与开发者套件。",
        "content": "## 核心亮点\n\n- **分布式多租户支持**\n- **自动化发布与监控**\n- **极速 Next.js 界面响应**",
        "content_type": "markdown",
        "cover_image": "https://images.unsplash.com/photo-1555066931-4365d14bab8c?w=800&auto=format&fit=crop&q=80",
        "status": "published",
        "publish_now": True,
        "visibility": "public",
        "allow_comment": True
    }

    print("正在发布新闻...")
    res = requests.post(f"{BASE_URL}/api/v1/cms/articles/", json=payload, headers=headers)
    resp_data = res.json()

    if res.status_code in (200, 201) and resp_data.get("success"):
        article_id = resp_data["data"]["id"]
        print(f"新闻发布成功！文章 ID: {article_id}")
        print("请打开 http://localhost:3000/news 验证。")
    else:
        print(f"发布失败: {resp_data}")

if __name__ == "__main__":
    publish_news()
```

---

### 方案 C：Node.js / TypeScript 脚本 (`publish_news.ts`)

```typescript
import axios from "axios";

const BASE_URL = "http://localhost:8000";
const TENANT_ID = "100";

async function main() {
  // 1. 登录
  const loginRes = await axios.post(`${BASE_URL}/api/v1/auth/login/`, {
    username: "admin_100",
    password: "admin_100"
  });

  const token = loginRes.data.data.token;

  // 2. 创建并发布新闻
  const articleRes = await axios.post(
    `${BASE_URL}/api/v1/cms/articles/`,
    {
      title: "LiPeaks Studio 2026 开发者生态全面启动",
      category_ids: [126], // News 分类
      excerpt: "LiPeaks 官方正式发布新一代开发者支持计划与开源协作体系。",
      content: "## 官方公告\n\n欢迎加入 LiPeaks Studio 开发者生态！",
      content_type: "markdown",
      cover_image: "https://images.unsplash.com/photo-1555066931-4365d14bab8c?w=800&auto=format&fit=crop&q=80",
      status: "published",
      publish_now: true,
      visibility: "public"
    },
    {
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Tenant-ID": TENANT_ID
      }
    }
  );

  console.log("发布成功:", articleRes.data);
}

main().catch(console.error);
```
