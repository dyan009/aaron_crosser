import json
import os
import socket
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    flash,
    g,
    get_flashed_messages,
    jsonify,
    redirect,
    render_template,
    request,
    Response,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
CLIPBOARD_FILE = DATA_DIR / "clipboard.json"
DATABASE_FILE = DATA_DIR / "crosser.db"
MAX_CONTENT_LENGTH = 1024 * 1024 * 1024  # 1 GB
DEFAULT_FILE_CATEGORY = "未分类"
DEFAULT_TEXT_CATEGORY = "常用"
TEMP_FILE_CATEGORY = "临时"
TEMP_FILE_CATEGORY_ALIASES = {TEMP_FILE_CATEGORY, "临时分类"}
SKILL_VERSION = "1.0"


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("CROSSER_SECRET_KEY", "crosser-dev-secret"),
        UPLOAD_FOLDER=str(UPLOAD_DIR),
        MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
        SESSION_COOKIE_NAME="crosser_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("CROSSER_COOKIE_SECURE", "").lower() == "true",
        DATABASE=str(DATABASE_FILE),
    )
    if test_config:
        app.config.update(test_config)

    ensure_data_dirs()
    init_database(app)
    register_database_hooks(app)
    register_request_hooks(app)

    @app.get("/")
    @login_required
    def index():
        clipboard = load_clipboard()
        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        return render_template(
            "index.html",
            clipboard_text=clipboard["content"],
            clipboard_updated=clipboard["updated_at"],
            lan_url=get_lan_url(request.host.split(":")[-1]),
            file_categories=list_upload_categories(),
            upload_messages=messages["upload"],
            clipboard_messages=messages["clipboard"],
            auth_messages=messages["auth"],
            current_user=session.get("username", ""),
            default_file_category=DEFAULT_FILE_CATEGORY,
            active_tab="home",
        )

    @app.get("/files")
    @login_required
    def files_page():
        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        category_filter = (request.args.get("category") or "").strip()
        return render_template(
            "files.html",
            files=list_uploaded_files(category_filter),
            file_categories=list_file_categories(),
            temp_files=list_temp_files(),
            selected_category=category_filter,
            upload_messages=messages["upload"],
            auth_messages=messages["auth"],
            current_user=session.get("username", ""),
            active_tab="files",
        )

    @app.get("/texts")
    @login_required
    def texts_page():
        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        category_filter = (request.args.get("category") or "").strip()
        return render_template(
            "texts.html",
            quick_texts=list_quick_texts(category_filter),
            text_categories=list_quick_text_categories(),
            selected_category=category_filter,
            library_messages=messages["library"],
            auth_messages=messages["auth"],
            current_user=session.get("username", ""),
            default_text_category=DEFAULT_TEXT_CATEGORY,
            active_tab="texts",
        )

    @app.get("/daily")
    @login_required
    def daily_page():
        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        selected_date = normalize_log_date(request.args.get("date", ""))
        current_user = session.get("username", "")
        daily_log = get_daily_log(current_user, selected_date)
        return render_template(
            "daily.html",
            daily_log=daily_log,
            selected_date=selected_date,
            previous_date=shift_log_date(selected_date, -1),
            next_date=shift_log_date(selected_date, 1),
            recent_logs=list_recent_daily_logs(current_user),
            daily_messages=messages["daily"],
            auth_messages=messages["auth"],
            current_user=current_user,
            active_tab="daily",
            today_date=datetime.now().strftime("%Y-%m-%d"),
        )

    @app.get("/api/clipboard")
    @login_required
    def clipboard_api():
        return jsonify({"ok": True, **load_clipboard()})

    @app.post("/api/clipboard")
    @login_required
    def save_clipboard_api():
        payload = request.get_json(silent=True) or request.form
        content = payload.get("content", "")
        save_clipboard(content)
        return jsonify({"ok": True, "message": "文字已保存", **load_clipboard()})

    @app.get("/api/files")
    @login_required
    def files_api():
        category = (request.args.get("category") or "").strip()
        return jsonify(
            {
                "ok": True,
                "files": list_uploaded_files(category),
                "categories": list_file_categories(),
                "upload_categories": list_upload_categories(),
                "temp_files": list_temp_files(),
                "temp_category": TEMP_FILE_CATEGORY,
                "selected_category": category,
            }
        )

    @app.get("/api/files/<int:file_id>")
    @login_required
    def file_detail_api(file_id: int):
        file_record = get_file_by_id(file_id)
        if not file_record:
            return jsonify({"ok": False, "message": "文件不存在"}), 404
        return jsonify({"ok": True, "file": serialize_file(file_record)})

    @app.post("/api/files/<int:file_id>/delete")
    @login_required
    def delete_file_api(file_id: int):
        file_record = get_file_by_id(file_id)
        if not file_record:
            return jsonify({"ok": False, "message": "文件不存在或已经删除"}), 404

        file_path = UPLOAD_DIR / file_record["stored_name"]
        if file_path.exists():
            file_path.unlink()

        remove_file_record(file_id)
        return jsonify(
            {
                "ok": True,
                "message": f"已删除文件：{file_record['original_name']}",
                "deleted_file_id": file_id,
            }
        )

    @app.get("/api/texts")
    @login_required
    def texts_api():
        category = (request.args.get("category") or "").strip()
        return jsonify(
            {
                "ok": True,
                "texts": list_quick_texts(category),
                "categories": list_quick_text_categories(),
                "selected_category": category,
            }
        )

    @app.get("/api/texts/<int:text_id>")
    @login_required
    def text_detail_api(text_id: int):
        quick_text = get_quick_text_full_by_id(text_id)
        if not quick_text:
            return jsonify({"ok": False, "message": "常用文本不存在"}), 404
        return jsonify({"ok": True, "text": dict(quick_text)})

    @app.post("/api/texts")
    @login_required
    def save_quick_text_api():
        payload = request.get_json(silent=True) or request.form
        title = (payload.get("title") or "").strip()
        category = resolve_text_category(payload)
        content = (payload.get("content") or "").strip()

        if len(title) < 2:
            return jsonify({"ok": False, "message": "常用文本标题至少需要 2 个字符"}), 400
        if not content:
            return jsonify({"ok": False, "message": "常用文本内容不能为空"}), 400

        text_id = create_quick_text(title, category, content)
        return jsonify(
            {
                "ok": True,
                "message": f"已保存常用文本：{title}",
                "text_id": text_id,
                "category": category,
            }
        )

    @app.post("/api/texts/<int:text_id>/delete")
    @login_required
    def delete_quick_text_api(text_id: int):
        quick_text = get_quick_text_by_id(text_id)
        if not quick_text:
            return jsonify({"ok": False, "message": "常用文本不存在或已经删除"}), 404

        remove_quick_text(text_id)
        return jsonify(
            {
                "ok": True,
                "message": f"已删除常用文本：{quick_text['title']}",
                "deleted_text_id": text_id,
            }
        )

    @app.get("/api/auth/session")
    def auth_session_api():
        return jsonify(
            {
                "ok": True,
                "initialized": has_users_for_health(),
                "authenticated": is_authenticated(),
                "username": session.get("username"),
            }
        )

    @app.post("/api/auth/login")
    def auth_login_api():
        if not has_users():
            return jsonify(
                {
                    "ok": False,
                    "message": "系统尚未初始化，请先访问 /setup 创建管理员账号",
                    "next": "/setup",
                }
            ), 400

        payload = request.get_json(silent=True) or request.form
        username = (payload.get("username") or "").strip()
        password = payload.get("password") or ""
        user = get_user_by_username(username)
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["authenticated"] = True
            session["username"] = user["username"]
            return jsonify({"ok": True, "message": "登录成功", "username": user["username"]})

        return jsonify({"ok": False, "message": "用户名或密码错误"}), 401

    @app.post("/api/auth/logout")
    @login_required
    def auth_logout_api():
        session.clear()
        return jsonify({"ok": True, "message": "已退出登录"})

    @app.get("/api/health")
    def health_api():
        return jsonify(
            {
                "ok": True,
                "service": "personal-transfer-hub",
                "skill_version": SKILL_VERSION,
                "has_users": has_users_for_health(),
                "authenticated": is_authenticated(),
            }
        )

    @app.get("/api/skill")
    def skill_api():
        return jsonify(build_skill_document())

    @app.get("/api/skill.md")
    def skill_markdown_api():
        return Response(build_skill_markdown(), mimetype="text/markdown; charset=utf-8")

    @app.get("/skill.md")
    def skill_markdown_shortcut():
        return Response(build_skill_markdown(), mimetype="text/markdown; charset=utf-8")

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if has_users():
            if is_authenticated():
                return redirect(url_for("index"))
            return redirect(url_for("login"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            if len(username) < 3:
                flash("用户名至少需要 3 个字符", "auth_error")
            elif len(password) < 6:
                flash("密码至少需要 6 个字符", "auth_error")
            elif password != confirm_password:
                flash("两次输入的密码不一致", "auth_error")
            else:
                create_user(username, password)
                session.clear()
                session["authenticated"] = True
                session["username"] = username
                flash("初始化完成，已自动登录", "auth")
                return redirect(url_for("index"))

        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        return render_template("setup.html", auth_messages=messages["auth"])

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not has_users():
            return redirect(url_for("setup"))

        if is_authenticated():
            return redirect(url_for("index"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")

            user = get_user_by_username(username)
            if user and check_password_hash(user["password_hash"], password):
                session.clear()
                session["authenticated"] = True
                session["username"] = user["username"]
                flash("登录成功", "auth")
                return redirect(url_for("index"))

            flash("用户名或密码错误", "auth_error")

        messages = split_flash_messages(get_flashed_messages(with_categories=True))
        return render_template("login.html", auth_messages=messages["auth"])

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        flash("你已退出登录", "auth")
        return redirect(url_for("login"))

    @app.post("/upload")
    @login_required
    def upload_files():
        incoming_files = request.files.getlist("files")
        category = resolve_upload_category(request.form)
        if not incoming_files or all(not item.filename for item in incoming_files):
            return upload_response(False, "没有检测到要上传的文件", category, error=True)

        saved_files = []
        for item in incoming_files:
            if not item or not item.filename:
                continue

            original_name = item.filename
            stored_name = unique_filename(normalize_filename(original_name))
            item.save(UPLOAD_DIR / stored_name)
            record_uploaded_file(original_name, stored_name, category)
            saved_files.append(original_name)

        if not saved_files:
            return upload_response(False, "文件上传失败，请重试", category, error=True)

        joined_names = "、".join(saved_files[:3])
        suffix = "" if len(saved_files) <= 3 else f" 等 {len(saved_files)} 个文件"
        return upload_response(True, f"上传成功：{joined_names}{suffix}", category)

    @app.post("/files/<int:file_id>/delete")
    @login_required
    def delete_file(file_id: int):
        file_record = get_file_by_id(file_id)
        if not file_record:
            flash("文件不存在或已经删除", "upload_error")
            return redirect(url_for("files_page", category=request.args.get("category", "")))

        file_path = UPLOAD_DIR / file_record["stored_name"]
        if file_path.exists():
            file_path.unlink()

        remove_file_record(file_id)
        flash(f"已删除文件：{file_record['original_name']}", "upload")
        return redirect(url_for("files_page", category=request.args.get("category", "")))

    @app.post("/files/<int:file_id>/category")
    @login_required
    def update_file_category(file_id: int):
        file_record = get_file_by_id(file_id)
        if not file_record:
            flash("文件不存在或已经删除", "upload_error")
            return redirect(url_for("files_page", category=request.args.get("category", "")))

        category = normalize_category(request.form.get("category", ""), DEFAULT_FILE_CATEGORY)
        update_file_record_category(file_id, category)
        flash(f"已更新分类：{file_record['original_name']}", "upload")
        return redirect(url_for("files_page", category=request.args.get("category", "")))

    @app.post("/clipboard")
    @login_required
    def save_clipboard_text():
        content = request.form.get("content", "")
        save_clipboard(content)
        flash("文字已保存", "clipboard")
        return redirect(url_for("index"))

    @app.post("/quick-texts")
    @login_required
    def save_quick_text():
        title = request.form.get("title", "").strip()
        category = resolve_text_category(request.form)
        content = request.form.get("content", "").strip()

        if len(title) < 2:
            flash("常用文本标题至少需要 2 个字符", "library_error")
            return redirect(url_for("texts_page", category=request.args.get("category", "")))
        if not content:
            flash("常用文本内容不能为空", "library_error")
            return redirect(url_for("texts_page", category=request.args.get("category", "")))

        create_quick_text(title, category, content)
        flash(f"已保存常用文本：{title}", "library")
        return redirect(url_for("texts_page", category=category))

    @app.post("/quick-texts/<int:text_id>/delete")
    @login_required
    def delete_quick_text(text_id: int):
        quick_text = get_quick_text_by_id(text_id)
        if not quick_text:
            flash("常用文本不存在或已经删除", "library_error")
            return redirect(url_for("texts_page", category=request.args.get("category", "")))

        remove_quick_text(text_id)
        flash(f"已删除常用文本：{quick_text['title']}", "library")
        return redirect(url_for("texts_page", category=request.args.get("category", "")))

    @app.post("/daily")
    @login_required
    def save_daily_log():
        log_date = normalize_log_date(request.form.get("log_date", ""))
        completed = request.form.get("completed", "").strip()
        blockers = request.form.get("blockers", "").strip()
        next_plan = request.form.get("next_plan", "").strip()
        notes = request.form.get("notes", "").strip()

        upsert_daily_log(
            session.get("username", ""),
            log_date,
            completed,
            blockers,
            next_plan,
            notes,
        )
        flash(f"已保存 {log_date} 的工作总结", "daily")
        return redirect(url_for("daily_page", date=log_date))

    @app.get("/download/<path:filename>")
    @login_required
    def download_file(filename: str):
        safe_name = Path(filename).name
        file_path = UPLOAD_DIR / safe_name
        if not file_path.exists() or not file_path.is_file():
            flash("文件不存在或已被移除", "upload_error")
            return redirect(url_for("index"))

        return send_from_directory(UPLOAD_DIR, safe_name, as_attachment=True)

    @app.errorhandler(413)
    def handle_file_too_large(_error):
        if wants_json():
            return jsonify({"ok": False, "message": "上传内容过大，请控制在 1GB 以内"}), 413
        flash("上传内容过大，请控制在 1GB 以内", "upload_error")
        return redirect(url_for("index"))

    return app


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    if not CLIPBOARD_FILE.exists():
        save_clipboard("")


def register_database_hooks(app: Flask) -> None:
    @app.teardown_appcontext
    def close_database(_error) -> None:
        database = g.pop("db", None)
        if database is not None:
            database.close()


def register_request_hooks(app: Flask) -> None:
    @app.before_request
    def cleanup_temp_files_daily() -> None:
        if request.endpoint in {"static"}:
            return
        prune_temp_files_if_needed()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(current_app_config("DATABASE"))
        g.db.row_factory = sqlite3.Row
    return g.db


def current_app_config(key: str):
    from flask import current_app

    return current_app.config[key]


def init_database(app: Flask) -> None:
    database_path = Path(app.config["DATABASE"])
    database_path.parent.mkdir(exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL DEFAULT '未分类',
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS quick_texts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '常用',
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                log_date TEXT NOT NULL,
                completed TEXT NOT NULL DEFAULT '',
                blockers TEXT NOT NULL DEFAULT '',
                next_plan TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(username, log_date)
            )
            """
        )
        connection.commit()
        sync_existing_files(connection)


def sync_existing_files(connection: sqlite3.Connection) -> None:
    existing = {
        row["stored_name"]
        for row in connection.execute("SELECT stored_name FROM files").fetchall()
    }
    for path in UPLOAD_DIR.iterdir():
        if not path.is_file() or path.name in existing:
            continue
        timestamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        connection.execute(
            """
            INSERT INTO files (original_name, stored_name, category, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (path.name, path.name, DEFAULT_FILE_CATEGORY, timestamp),
        )
    connection.commit()


def has_users() -> bool:
    row = get_db().execute("SELECT COUNT(*) AS count FROM users").fetchone()
    return bool(row["count"])


def has_users_for_health() -> bool:
    try:
        return has_users()
    except sqlite3.Error:
        return False


def get_user_by_username(username: str) -> sqlite3.Row | None:
    return get_db().execute(
        "SELECT id, username, password_hash FROM users WHERE username = ?",
        (username,),
    ).fetchone()


def create_user(username: str, password: str) -> None:
    get_db().execute(
        """
        INSERT INTO users (username, password_hash, created_at)
        VALUES (?, ?, ?)
        """,
        (
            username,
            generate_password_hash(password),
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )
    get_db().commit()


def record_uploaded_file(original_name: str, stored_name: str, category: str) -> None:
    cursor = get_db().execute(
        """
        INSERT INTO files (original_name, stored_name, category, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            original_name,
            stored_name,
            category,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )
    get_db().commit()
    return cursor.lastrowid


def list_temp_files() -> list[dict[str, str]]:
    query = """
        SELECT id, original_name, stored_name, category, created_at
        FROM files
        WHERE category IN ({placeholders})
        ORDER BY datetime(created_at) DESC, id DESC
    """.format(placeholders=",".join("?" for _ in TEMP_FILE_CATEGORY_ALIASES))
    rows = get_db().execute(query, tuple(TEMP_FILE_CATEGORY_ALIASES)).fetchall()
    files = []
    for row in rows:
        file_path = UPLOAD_DIR / row["stored_name"]
        if not file_path.exists() or not file_path.is_file():
            continue
        stat = file_path.stat()
        files.append(
            {
                "id": row["id"],
                "name": row["original_name"],
                "stored_name": row["stored_name"],
                "category": row["category"],
                "size": format_size(stat.st_size),
                "mtime": row["created_at"],
            }
        )
    return files


def wants_json() -> bool:
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept


def upload_response(ok: bool, message: str, category: str, error: bool = False):
    if wants_json():
        status = 200 if ok else 400
        return jsonify(
            {
                "ok": ok,
                "message": message,
                "files": list_uploaded_files(category if ok else ""),
                "categories": list_file_categories(),
                "selected_category": category if ok else "",
            }
        ), status

    flash(message, "upload_error" if error else "upload")
    return redirect(url_for("index"))


def list_uploaded_files(category: str = "") -> list[dict[str, str]]:
    query = "SELECT id, original_name, stored_name, category, created_at FROM files"
    params: tuple = ()
    if category:
        query += " WHERE category = ?"
        params = (category,)
    query += " ORDER BY datetime(created_at) DESC, id DESC"

    rows = get_db().execute(query, params).fetchall()
    files = []
    for row in rows:
        file_path = UPLOAD_DIR / row["stored_name"]
        if not file_path.exists() or not file_path.is_file():
            continue
        stat = file_path.stat()
        files.append(
            {
                "id": row["id"],
                "name": row["original_name"],
                "stored_name": row["stored_name"],
                "category": row["category"],
                "size": format_size(stat.st_size),
                "mtime": row["created_at"],
            }
        )
    return files


def get_file_by_id(file_id: int) -> sqlite3.Row | None:
    return get_db().execute(
        "SELECT id, original_name, stored_name, category, created_at FROM files WHERE id = ?",
        (file_id,),
    ).fetchone()


def serialize_file(file_row: sqlite3.Row) -> dict[str, str | int]:
    file_path = UPLOAD_DIR / file_row["stored_name"]
    size = format_size(file_path.stat().st_size) if file_path.exists() else "0 B"
    return {
        "id": file_row["id"],
        "name": file_row["original_name"],
        "stored_name": file_row["stored_name"],
        "category": file_row["category"],
        "size": size,
        "mtime": file_row["created_at"],
    }


def remove_file_record(file_id: int) -> None:
    get_db().execute("DELETE FROM files WHERE id = ?", (file_id,))
    get_db().commit()


def update_file_record_category(file_id: int, category: str) -> None:
    get_db().execute(
        "UPDATE files SET category = ? WHERE id = ?",
        (category, file_id),
    )
    get_db().commit()


def list_file_categories() -> list[str]:
    rows = get_db().execute(
        "SELECT DISTINCT category FROM files ORDER BY category COLLATE NOCASE"
    ).fetchall()
    categories = [
        row["category"]
        for row in rows
        if row["category"] and row["category"] not in TEMP_FILE_CATEGORY_ALIASES
    ]
    if DEFAULT_FILE_CATEGORY not in categories:
        categories.insert(0, DEFAULT_FILE_CATEGORY)
    return categories


def list_upload_categories() -> list[str]:
    categories = list_file_categories()
    if TEMP_FILE_CATEGORY not in categories:
        categories.append(TEMP_FILE_CATEGORY)
    return categories


def get_meta_value(key: str) -> str | None:
    row = get_db().execute(
        "SELECT value FROM app_meta WHERE key = ?",
        (key,),
    ).fetchone()
    return row["value"] if row else None


def set_meta_value(key: str, value: str) -> None:
    get_db().execute(
        """
        INSERT INTO app_meta (key, value)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    get_db().commit()


def prune_temp_files_if_needed() -> None:
    today = datetime.now().date().isoformat()
    last_run = get_meta_value("temp_cleanup_date")
    if last_run == today:
        return

    cutoff_date = datetime.now().date()
    temp_rows = get_db().execute(
        """
        SELECT id, original_name, stored_name, created_at
        FROM files
        WHERE category IN ({placeholders})
        """.format(placeholders=",".join("?" for _ in TEMP_FILE_CATEGORY_ALIASES)),
        tuple(TEMP_FILE_CATEGORY_ALIASES),
    ).fetchall()

    for row in temp_rows:
        try:
            created_date = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S").date()
        except ValueError:
            created_date = cutoff_date - timedelta(days=1)

        if created_date < cutoff_date:
            file_path = UPLOAD_DIR / row["stored_name"]
            if file_path.exists():
                file_path.unlink()
            remove_file_record(row["id"])

    set_meta_value("temp_cleanup_date", today)


def create_quick_text(title: str, category: str, content: str) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor = get_db().execute(
        """
        INSERT INTO quick_texts (title, category, content, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (title, category, content, now, now),
    )
    get_db().commit()
    return cursor.lastrowid


def list_quick_texts(category: str = "") -> list[dict[str, str]]:
    query = """
        SELECT id, title, category, content, created_at, updated_at
        FROM quick_texts
    """
    params: tuple = ()
    if category:
        query += " WHERE category = ?"
        params = (category,)
    query += " ORDER BY datetime(updated_at) DESC, id DESC"
    rows = get_db().execute(query, params).fetchall()
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "category": row["category"],
            "content": row["content"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


def get_quick_text_by_id(text_id: int) -> sqlite3.Row | None:
    return get_db().execute(
        "SELECT id, title, category FROM quick_texts WHERE id = ?",
        (text_id,),
    ).fetchone()


def get_quick_text_full_by_id(text_id: int) -> sqlite3.Row | None:
    return get_db().execute(
        """
        SELECT id, title, category, content, created_at, updated_at
        FROM quick_texts
        WHERE id = ?
        """,
        (text_id,),
    ).fetchone()


def remove_quick_text(text_id: int) -> None:
    get_db().execute("DELETE FROM quick_texts WHERE id = ?", (text_id,))
    get_db().commit()


def list_quick_text_categories() -> list[str]:
    rows = get_db().execute(
        "SELECT DISTINCT category FROM quick_texts ORDER BY category COLLATE NOCASE"
    ).fetchall()
    categories = [row["category"] for row in rows if row["category"]]
    if DEFAULT_TEXT_CATEGORY not in categories:
        categories.insert(0, DEFAULT_TEXT_CATEGORY)
    return categories


def normalize_category(value: str, fallback: str) -> str:
    cleaned = " ".join(value.split()).strip()
    return cleaned[:40] if cleaned else fallback


def resolve_upload_category(form) -> str:
    custom_category = form.get("custom_category", "")
    selected_category = form.get("existing_category", "")
    legacy_category = form.get("category", "")

    if custom_category.strip():
        return normalize_category(custom_category, DEFAULT_FILE_CATEGORY)
    if selected_category.strip():
        return normalize_category(selected_category, DEFAULT_FILE_CATEGORY)
    return normalize_category(legacy_category, DEFAULT_FILE_CATEGORY)


def resolve_text_category(form) -> str:
    custom_category = form.get("custom_text_category", "")
    selected_category = form.get("existing_text_category", "")
    legacy_category = form.get("category", "")

    if custom_category.strip():
        return normalize_category(custom_category, DEFAULT_TEXT_CATEGORY)
    if selected_category.strip():
        return normalize_category(selected_category, DEFAULT_TEXT_CATEGORY)
    return normalize_category(legacy_category, DEFAULT_TEXT_CATEGORY)


def normalize_log_date(value: str) -> str:
    try:
        parsed = datetime.strptime((value or "").strip(), "%Y-%m-%d")
        return parsed.strftime("%Y-%m-%d")
    except ValueError:
        return datetime.now().strftime("%Y-%m-%d")


def shift_log_date(log_date: str, days: int) -> str:
    parsed = datetime.strptime(log_date, "%Y-%m-%d")
    return (parsed + timedelta(days=days)).strftime("%Y-%m-%d")


def get_daily_log(username: str, log_date: str) -> dict[str, str]:
    row = get_db().execute(
        """
        SELECT completed, blockers, next_plan, notes, updated_at
        FROM daily_logs
        WHERE username = ? AND log_date = ?
        """,
        (username, log_date),
    ).fetchone()
    if not row:
        return {
            "completed": "",
            "blockers": "",
            "next_plan": "",
            "notes": "",
            "updated_at": "",
        }
    return {
        "completed": row["completed"],
        "blockers": row["blockers"],
        "next_plan": row["next_plan"],
        "notes": row["notes"],
        "updated_at": row["updated_at"],
    }


def upsert_daily_log(
    username: str,
    log_date: str,
    completed: str,
    blockers: str,
    next_plan: str,
    notes: str,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    get_db().execute(
        """
        INSERT INTO daily_logs (
            username, log_date, completed, blockers, next_plan, notes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(username, log_date) DO UPDATE SET
            completed = excluded.completed,
            blockers = excluded.blockers,
            next_plan = excluded.next_plan,
            notes = excluded.notes,
            updated_at = excluded.updated_at
        """,
        (username, log_date, completed, blockers, next_plan, notes, now, now),
    )
    get_db().commit()


def list_recent_daily_logs(username: str, limit: int = 7) -> list[dict[str, str]]:
    rows = get_db().execute(
        """
        SELECT log_date, completed, blockers, next_plan, updated_at
        FROM daily_logs
        WHERE username = ?
        ORDER BY log_date DESC, datetime(updated_at) DESC
        LIMIT ?
        """,
        (username, limit),
    ).fetchall()
    return [
        {
            "log_date": row["log_date"],
            "updated_at": row["updated_at"],
            "preview": build_daily_log_preview(row["completed"], row["blockers"], row["next_plan"]),
        }
        for row in rows
    ]


def build_daily_log_preview(completed: str, blockers: str, next_plan: str) -> str:
    for value in (completed, blockers, next_plan):
        cleaned = " ".join(value.split()).strip()
        if cleaned:
            return cleaned[:72] + ("..." if len(cleaned) > 72 else "")
    return "这一天还没有填写内容"


def is_authenticated() -> bool:
    return bool(session.get("authenticated"))


def login_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not has_users():
            return redirect(url_for("setup"))
        if not is_authenticated():
            flash("请先登录后再使用传输站", "auth_error")
            return redirect(url_for("login"))
        return view_func(*args, **kwargs)

    return wrapped_view


def save_clipboard(content: str) -> None:
    payload = {
        "content": content,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    CLIPBOARD_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_clipboard() -> dict[str, str]:
    if not CLIPBOARD_FILE.exists():
        return {"content": "", "updated_at": "未保存"}

    try:
        data = json.loads(CLIPBOARD_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"content": "", "updated_at": "读取失败"}

    return {
        "content": str(data.get("content", "")),
        "updated_at": str(data.get("updated_at", "未保存")),
    }


def format_size(size: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def normalize_filename(filename: str) -> str:
    safe_name = secure_filename(filename)
    if safe_name:
        return safe_name
    suffix = Path(filename).suffix
    return f"file-{datetime.now().strftime('%Y%m%d%H%M%S')}{suffix}"


def unique_filename(original_name: str) -> str:
    candidate = Path(original_name).name
    target = UPLOAD_DIR / candidate
    if not target.exists():
        return candidate

    stem = target.stem
    suffix = target.suffix
    index = 1
    while True:
        next_name = f"{stem}-{index}{suffix}"
        if not (UPLOAD_DIR / next_name).exists():
            return next_name
        index += 1


def get_lan_url(port: str) -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip_address = sock.getsockname()[0]
    except OSError:
        return ""
    return f"http://{ip_address}:{port}"


def split_flash_messages(messages: list[tuple[str, str]]) -> dict[str, list[dict[str, str]]]:
    grouped = {"upload": [], "clipboard": [], "auth": [], "library": [], "daily": []}
    for category, message in messages:
        if category in {"upload", "upload_error"}:
            grouped["upload"].append(
                {
                    "level": "ok" if category == "upload" else "error",
                    "text": message,
                }
            )
        elif category in {"clipboard", "clipboard_error"}:
            grouped["clipboard"].append(
                {
                    "level": "ok" if category == "clipboard" else "error",
                    "text": message,
                }
            )
        elif category in {"auth", "auth_error"}:
            grouped["auth"].append(
                {
                    "level": "ok" if category == "auth" else "error",
                    "text": message,
                }
            )
        elif category in {"library", "library_error"}:
            grouped["library"].append(
                {
                    "level": "ok" if category == "library" else "error",
                    "text": message,
                }
            )
        elif category in {"daily", "daily_error"}:
            grouped["daily"].append(
                {
                    "level": "ok" if category == "daily" else "error",
                    "text": message,
                }
            )
    return grouped


def build_skill_document() -> dict:
    return {
        "skill_name": "personal_transfer_hub",
        "version": SKILL_VERSION,
        "purpose": "供大模型理解并操作本系统，用于文件上传下载删除、临时分类管理、共享剪贴板和常用文本知识分类。",
        "authentication": {
            "type": "Flask session cookie",
            "cookie_name": "crosser_session",
            "login_api": "/api/auth/login",
            "logout_api": "/api/auth/logout",
            "session_api": "/api/auth/session",
            "initialization_rule": "若系统未初始化，必须先由人类访问 /setup 创建管理员账号。",
        },
        "site_structure": {
            "home_page": {
                "path": "/",
                "purpose": "上传文件、共享文字",
            },
            "files_page": {
                "path": "/files",
                "purpose": "查看普通分类文件与临时分类文件，支持下载和删除",
            },
            "texts_page": {
                "path": "/texts",
                "purpose": "查看和新增常用文本，按分类管理",
            },
            "daily_page": {
                "path": "/daily",
                "purpose": "按日期记录每天的工作总结，支持回看历史日报",
            },
        },
        "special_rules": {
            "temp_category": {
                "primary_name": TEMP_FILE_CATEGORY,
                "aliases": sorted(TEMP_FILE_CATEGORY_ALIASES),
                "description": "临时分类文件会在每天第一次访问应用时自动清理前一天及更早的文件。",
            },
            "upload_limit": "单次上传大小限制 1GB",
        },
        "recommended_flow": [
            "先调用 GET /api/health 或 GET /api/auth/session 检查系统是否已初始化、是否已登录。",
            "若未登录，调用 POST /api/auth/login，并在后续请求中复用 session cookie。",
            "读取剪贴板使用 GET /api/clipboard，更新剪贴板使用 POST /api/clipboard。",
            "上传文件使用 POST /upload，内容类型必须是 multipart/form-data。",
            "查询文件使用 GET /api/files。",
            "查询常用文本使用 GET /api/texts，新增常用文本使用 POST /api/texts。",
            "删除文件和文本分别调用 /api/files/<id>/delete 与 /api/texts/<id>/delete。",
        ],
        "apis": [
            {
                "path": "/api/health",
                "method": "GET",
                "auth_required": False,
                "purpose": "查看服务状态、初始化状态与当前是否已登录",
            },
            {
                "path": "/api/auth/session",
                "method": "GET",
                "auth_required": False,
                "purpose": "查看当前 session 是否已登录",
                "response_fields": ["ok", "initialized", "authenticated", "username"],
            },
            {
                "path": "/api/auth/login",
                "method": "POST",
                "auth_required": False,
                "request_json": {"username": "string", "password": "string"},
                "purpose": "登录并建立 session cookie",
            },
            {
                "path": "/api/auth/logout",
                "method": "POST",
                "auth_required": True,
                "purpose": "退出登录并清理 session",
            },
            {
                "path": "/api/clipboard",
                "method": "GET",
                "auth_required": True,
                "purpose": "读取共享剪贴板",
                "response_fields": ["ok", "content", "updated_at"],
            },
            {
                "path": "/api/clipboard",
                "method": "POST",
                "auth_required": True,
                "request_json": {"content": "string"},
                "purpose": "保存共享剪贴板",
            },
            {
                "path": "/upload",
                "method": "POST",
                "auth_required": True,
                "content_type": "multipart/form-data",
                "purpose": "上传一个或多个文件",
                "request_fields": {
                    "existing_category": "已有分类，可为空",
                    "custom_category": "自定义分类，可为空",
                    "files": "一个或多个文件字段，字段名必须是 files",
                },
                "notes": [
                    "如果 custom_category 非空，则优先使用 custom_category。",
                    "AJAX 上传建议携带 X-Requested-With: XMLHttpRequest 和 Accept: application/json。",
                    f"临时文件分类建议使用 {TEMP_FILE_CATEGORY}。",
                ],
            },
            {
                "path": "/api/files",
                "method": "GET",
                "auth_required": True,
                "purpose": "读取文件列表、普通分类、可上传分类、临时文件列表",
                "query_params": {"category": "可选，按普通分类筛选"},
                "response_fields": [
                    "ok",
                    "files",
                    "categories",
                    "upload_categories",
                    "temp_files",
                    "temp_category",
                    "selected_category",
                ],
            },
            {
                "path": "/api/files/<file_id>",
                "method": "GET",
                "auth_required": True,
                "purpose": "读取单个文件元数据",
            },
            {
                "path": "/api/files/<file_id>/delete",
                "method": "POST",
                "auth_required": True,
                "purpose": "删除单个文件及其物理文件",
            },
            {
                "path": "/download/<stored_name>",
                "method": "GET",
                "auth_required": True,
                "purpose": "下载文件二进制",
                "notes": ["stored_name 是系统存储文件名，不一定等于原始文件名。"],
            },
            {
                "path": "/api/texts",
                "method": "GET",
                "auth_required": True,
                "purpose": "读取常用文本列表和分类",
                "query_params": {"category": "可选，按分类筛选"},
            },
            {
                "path": "/api/texts/<text_id>",
                "method": "GET",
                "auth_required": True,
                "purpose": "读取单条常用文本详情",
            },
            {
                "path": "/api/texts",
                "method": "POST",
                "auth_required": True,
                "purpose": "新增常用文本",
                "request_json": {
                    "title": "string，至少 2 个字符",
                    "existing_text_category": "已有分类，可为空",
                    "custom_text_category": "自定义分类，可为空",
                    "content": "string，不能为空",
                },
            },
            {
                "path": "/api/texts/<text_id>/delete",
                "method": "POST",
                "auth_required": True,
                "purpose": "删除单条常用文本",
            },
        ],
        "data_models": {
            "file": {
                "id": "integer",
                "name": "原始文件名",
                "stored_name": "服务器存储文件名",
                "category": "分类名称",
                "size": "格式化文件大小",
                "mtime": "上传时间，格式 YYYY-MM-DD HH:MM:SS",
            },
            "text": {
                "id": "integer",
                "title": "标题",
                "category": "分类名称",
                "content": "正文内容",
                "created_at": "创建时间",
                "updated_at": "更新时间",
            },
            "clipboard": {
                "content": "共享文字内容",
                "updated_at": "最近更新时间",
            },
        },
        "error_rules": [
            "未登录访问受保护 API 时，应先调用 /api/auth/login 建立 session。",
            "文件过大时，上传接口可能返回 413 和错误消息。",
            "删除不存在的文件或文本时，相关 JSON API 返回 404。",
        ],
    }


def build_skill_markdown() -> str:
    skill = build_skill_document()
    lines: list[str] = []
    lines.append(f"# {skill['skill_name']}")
    lines.append("")
    lines.append(f"- Version: `{skill['version']}`")
    lines.append(f"- Purpose: {skill['purpose']}")
    lines.append("")
    lines.append("## Authentication")
    lines.append("")
    auth = skill["authentication"]
    lines.append(f"- Type: `{auth['type']}`")
    lines.append(f"- Cookie name: `{auth['cookie_name']}`")
    lines.append(f"- Login API: `{auth['login_api']}`")
    lines.append(f"- Logout API: `{auth['logout_api']}`")
    lines.append(f"- Session API: `{auth['session_api']}`")
    lines.append(f"- Initialization rule: {auth['initialization_rule']}")
    lines.append("")
    lines.append("## Site Structure")
    lines.append("")
    for _, page in skill["site_structure"].items():
        lines.append(f"- `{page['path']}`: {page['purpose']}")
    lines.append("")
    lines.append("## Special Rules")
    lines.append("")
    temp = skill["special_rules"]["temp_category"]
    lines.append(f"- Temp category primary name: `{temp['primary_name']}`")
    lines.append(f"- Temp category aliases: {', '.join(f'`{name}`' for name in temp['aliases'])}")
    lines.append(f"- Temp category behavior: {temp['description']}")
    lines.append(f"- Upload limit: {skill['special_rules']['upload_limit']}")
    lines.append("")
    lines.append("## Recommended Flow")
    lines.append("")
    for item in skill["recommended_flow"]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## APIs")
    lines.append("")
    for api in skill["apis"]:
        lines.append(f"### `{api['method']} {api['path']}`")
        lines.append("")
        lines.append(f"- Auth required: `{api['auth_required']}`")
        lines.append(f"- Purpose: {api['purpose']}")
        if "content_type" in api:
            lines.append(f"- Content-Type: `{api['content_type']}`")
        if "query_params" in api:
            lines.append(f"- Query params: `{json.dumps(api['query_params'], ensure_ascii=False)}`")
        if "request_json" in api:
            lines.append(f"- Request JSON: `{json.dumps(api['request_json'], ensure_ascii=False)}`")
        if "request_fields" in api:
            lines.append(f"- Request fields: `{json.dumps(api['request_fields'], ensure_ascii=False)}`")
        if "response_fields" in api:
            lines.append(f"- Response fields: `{json.dumps(api['response_fields'], ensure_ascii=False)}`")
        if "notes" in api:
            lines.append("- Notes:")
            for note in api["notes"]:
                lines.append(f"  - {note}")
        lines.append("")
    lines.append("## Data Models")
    lines.append("")
    for name, schema in skill["data_models"].items():
        lines.append(f"### `{name}`")
        lines.append("")
        for key, value in schema.items():
            lines.append(f"- `{key}`: {value}")
        lines.append("")
    lines.append("## Error Rules")
    lines.append("")
    for item in skill["error_rules"]:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)
