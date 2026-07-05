# Personal Transfer Hub

一个基于 Flask 的个人传输网站，适合在同一局域网里的电脑、手机、平板之间传文件和同步文字。

## 功能

- SQLite 用户库、首次启动初始化账号
- 登录页面、鉴权和 session cookie
- 首页专注上传文件和共享文字
- 文件分类、删除、下载
- 共享文字 / 剪贴板内容
- 常用文本固化与知识分类
- 剪贴板和文件列表自动刷新
- 拖拽上传和上传进度条
- 移动端和桌面端都可用

## 环境

项目使用 `conda` 环境 `crosser`。

## 启动

```bash
conda run -n crosser python app.py
```

启动后可访问：

```text
http://127.0.0.1:8000
```

如果同一局域网内的其他设备要访问，请使用当前电脑的局域网 IP，例如：

```text
http://192.168.1.23:8000
```

## 服务器部署

先安装依赖：

```bash
pip install -r requirements.txt
```

推荐使用 `gunicorn` 启动：

```bash
gunicorn -w 2 -b 0.0.0.0:8000 app:app
```

如果你希望长期运行，建议配合 `systemd`。项目里已经提供了一个示例文件：

- `deploy/crosser.service`

使用前请先按你的服务器实际情况修改：

- `User`
- `WorkingDirectory`
- `ExecStart`
- `Environment=CROSSER_SECRET_KEY=...`

修改完成后，可以复制到系统目录并启动：

```bash
sudo cp deploy/crosser.service /etc/systemd/system/crosser.service
sudo systemctl daemon-reload
sudo systemctl enable --now crosser
sudo systemctl status crosser
```

如果你要通过 Nginx 或其他反向代理走 HTTPS，建议同时设置：

```bash
CROSSER_COOKIE_SECURE=true
```

还建议把默认开发密钥换掉，生产环境务必设置一个自己的强随机值：

```bash
CROSSER_SECRET_KEY=your-own-long-random-secret
```

## 初始化与登录

第一次启动时，如果数据库里还没有用户，系统会自动跳转到初始化页面，让你先创建管理员账号。

账号信息会保存在本地 SQLite 数据库：

- 数据库文件：`data/crosser.db`
- 密码存储方式：哈希，不是明文

Cookie 基于 Flask `session`，已启用 `HttpOnly` 和 `SameSite=Lax`。如果你通过 HTTPS 部署，可以再设置：

```bash
CROSSER_COOKIE_SECURE=true
```

## 数据目录

- 上传文件保存在 `data/uploads/`
- 剪贴板文字保存在 `data/clipboard.json`
- 登录用户保存在 `data/crosser.db`

## 面向大模型的 Skill 接口

系统已提供一个机器可读的说明接口，供大模型了解本系统的页面结构、鉴权方式、接口能力和推荐操作流程：

```text
GET /api/skill
```

同时也提供 Markdown 版本：

```text
GET /api/skill.md
GET /skill.md
```

推荐先读取：

- `GET /api/health`
- `GET /api/auth/session`
- `GET /api/skill`
- `GET /api/skill.md`

## 关键 JSON API

- `POST /api/auth/login`：登录并建立 session cookie
- `POST /api/auth/logout`：退出登录
- `GET /api/clipboard`：读取共享剪贴板
- `POST /api/clipboard`：写入共享剪贴板
- `GET /api/files`：读取文件列表、普通分类、上传可用分类、临时文件列表
- `GET /api/files/<file_id>`：读取单个文件元数据
- `POST /api/files/<file_id>/delete`：删除单个文件
- `GET /api/texts`：读取常用文本和分类
- `GET /api/texts/<text_id>`：读取单条常用文本详情
- `POST /api/texts`：新增常用文本
- `POST /api/texts/<text_id>/delete`：删除单条常用文本

说明：

- 上传文件仍然使用 `POST /upload`，内容类型必须是 `multipart/form-data`
- 受保护 API 需要先登录，并在后续请求中复用同一个 `crosser_session` cookie

## 新增内容管理

- 首页只保留“上传文件”和“共享文字”
- 文件管理拆分到独立的“文件”页面
- 常用文本拆分到独立的“常用文本”页面
- 上传文件时可以填写分类，例如 `视频`、`证件`、`项目资料`
- 首页上传时可以直接选择 `临时分类`
- 文件页会先展示全部分类，再在下方展示当前分类的文件列表
- 文件页最下方会单独展示“临时分类”
- 常用文本页保持同样布局，先展示分类，再展示当前分类的文本内容
- 文件资料库里可以按分类筛选、修改分类、删除文件
- 可以把长期常用的内容保存到“常用文本库”，并按分类管理
- 旧版本中已经存在于 `data/uploads/` 的文件，启动时会自动同步到数据库元数据中
- 剪贴板内容会定时自动刷新，文件资料库也会自动同步最新列表
- 上传支持点击选择和拖拽文件，上传过程中会显示实时进度
- 临时分类的文件会在每天第一次访问时，自动清理前一天及更早的文件

## 注意

- 当前版本适合个人内网使用，已经有基础登录保护，但仍建议使用强密码
- 单次上传大小限制为 1GB
- 如果后续要放到公网使用，建议再加访问密码、过期清理和 HTTPS
