import html

import psycopg
from flask import (
    Flask,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from psycopg.rows import dict_row
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config.from_object("project.config.Config")

PAGE_SIZE = 20


def get_db():
    if "db" not in g:
        g.db = psycopg.connect(app.config["DATABASE_URL"], row_factory=dict_row)
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def current_user():
    return {
        "id_users": session.get("id_users"),
        "screen_name": session.get("screen_name"),
    }


@app.context_processor
def inject_user():
    return {"current_user": current_user()}


HOME_QUERY = """
    SELECT t.id_tweets, t.text, t.created_at, u.screen_name
    FROM tweets t
    JOIN users u ON u.id_users = t.id_users
    ORDER BY t.created_at DESC, t.id_tweets DESC
    LIMIT %s
"""

HOME_QUERY_BEFORE = """
    SELECT t.id_tweets, t.text, t.created_at, u.screen_name
    FROM tweets t
    JOIN users u ON u.id_users = t.id_users
    WHERE (t.created_at, t.id_tweets) < (%s::timestamptz, %s::bigint)
    ORDER BY t.created_at DESC, t.id_tweets DESC
    LIMIT %s
"""


@app.route("/")
def home():
    before_created_at = request.args.get("before_created_at")
    before_id = None
    if request.args.get("before_id") is not None:
        try:
            before_id = int(request.args["before_id"])
        except ValueError:
            before_id = None

    conn = get_db()
    rows = []
    try:
        with conn.cursor() as cur:
            if before_created_at is not None and before_id is not None:
                cur.execute(
                    HOME_QUERY_BEFORE,
                    (before_created_at, before_id, PAGE_SIZE + 1),
                )
            else:
                cur.execute(HOME_QUERY, (PAGE_SIZE + 1,))
            rows = cur.fetchall()
    except Exception:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute(HOME_QUERY, (PAGE_SIZE + 1,))
            rows = cur.fetchall()

    has_more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    for row in rows:
        row["text"] = html.unescape(row["text"])

    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = {"created_at": last["created_at"], "id": last["id_tweets"]}

    return render_template("index.html", tweets=rows, next_cursor=next_cursor)


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("id_users"):
        return redirect(url_for("home"))

    error = None
    if request.method == "POST":
        screen_name = request.form.get("screen_name", "").strip()
        password = request.form.get("password", "")

        if not screen_name or not password:
            error = "Please enter a username and password."
        else:
            conn = get_db()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.id_users, u.screen_name, c.password_hash
                    FROM users u
                    JOIN credentials c ON c.id_users = u.id_users
                    WHERE u.screen_name = %s
                    """,
                    (screen_name,),
                )
                user = cur.fetchone()

            if user is None or not check_password_hash(
                user["password_hash"], password
            ):
                error = "Incorrect username or password."
            else:
                session["id_users"] = user["id_users"]
                session["screen_name"] = user["screen_name"]
                return redirect(url_for("home"))

    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/create_account", methods=["GET", "POST"])
def create_account():
    if session.get("id_users"):
        return redirect(url_for("home"))

    error = None
    if request.method == "POST":
        screen_name = request.form.get("screen_name", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not screen_name or not password:
            error = "Please enter a username and password."
        elif password != confirm_password:
            error = "Passwords do not match."
        else:
            conn = get_db()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO users (screen_name) VALUES (%s)"
                        " RETURNING id_users",
                        (screen_name,),
                    )
                    id_users = cur.fetchone()["id_users"]
                    cur.execute(
                        "INSERT INTO credentials (id_users, password_hash)"
                        " VALUES (%s, %s)",
                        (id_users, generate_password_hash(password)),
                    )
                conn.commit()
            except psycopg.errors.UniqueViolation:
                conn.rollback()
                error = "That username is already taken."
            else:
                session["id_users"] = id_users
                session["screen_name"] = screen_name
                return redirect(url_for("home"))

    return render_template("create_account.html", error=error)


@app.route("/create_message", methods=["GET", "POST"])
def create_message():
    if not session.get("id_users"):
        return redirect(url_for("login"))

    error = None
    if request.method == "POST":
        text = request.form.get("text", "").strip()
        if not text:
            error = "Message cannot be empty."
        else:
            conn = get_db()
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO tweets (id_users, text) VALUES (%s, %s)",
                    (session["id_users"], text),
                )
            conn.commit()
            return redirect(url_for("home"))

    return render_template("create_message.html", error=error)


@app.route("/static/<path:filename>")
def staticfiles(filename):
    return send_from_directory(app.config["STATIC_FOLDER"], filename)
