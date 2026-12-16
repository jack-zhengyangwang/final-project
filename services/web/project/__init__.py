import html
import re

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
MAX_SCREEN_NAME_LENGTH = 50
MAX_PASSWORD_LENGTH = 200
MAX_MESSAGE_LENGTH = 1000
MAX_SEARCH_LENGTH = 200


def clean_input(value):
    """Strip NUL characters, which postgres text columns cannot store."""
    return value.replace("\x00", "") if value else value


def extract_words(text):
    """Lowercase alphabetic words, matching how the words table is built."""
    return re.findall(r"[a-zA-Z']+", text.lower())


def highlight(text, words):
    """Escape text for safe HTML output, then wrap matching words in
    <mark> tags. The escaping happens first, so raw HTML in a tweet can
    never reach the page even though the result is rendered with |safe.
    """
    escaped = html.escape(text)
    for word in sorted(set(words), key=len, reverse=True):
        if not word:
            continue
        pattern = re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)
        escaped = pattern.sub(lambda m: f"<mark>{m.group(0)}</mark>", escaped)
    return escaped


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


@app.before_request
def validate_session_user():
    id_users = session.get("id_users")
    if id_users is None or request.endpoint in ("login", "staticfiles"):
        return None

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM users WHERE id_users = %s", (id_users,))
        if cur.fetchone() is None:
            session.clear()
            return redirect(url_for("login"))
    return None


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


SEARCH_QUERY = """
    SELECT t.id_tweets, t.text, t.created_at, u.screen_name
    FROM tweets t
    JOIN users u ON u.id_users = t.id_users
    WHERE t.fts @@ plainto_tsquery('english', %s)
    ORDER BY t.fts <=> plainto_tsquery('english', %s)
    LIMIT %s OFFSET %s
"""


@app.route("/search")
def search():
    query_text = clean_input(request.args.get("q", "")).strip()[:MAX_SEARCH_LENGTH]

    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    if page < 1:
        page = 1
    offset = (page - 1) * PAGE_SIZE

    tweets = []
    has_more = False
    suggestion = None

    if query_text:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT numnode(plainto_tsquery('english', %s)) = 0 AS is_empty",
                (query_text,),
            )
            is_empty = cur.fetchone()["is_empty"]

            if not is_empty:
                cur.execute(
                    SEARCH_QUERY,
                    (query_text, query_text, PAGE_SIZE + 1, offset),
                )
                tweets = cur.fetchall()
                has_more = len(tweets) > PAGE_SIZE
                tweets = tweets[:PAGE_SIZE]

                query_words = list(dict.fromkeys(extract_words(query_text)))
                for tweet in tweets:
                    tweet["text"] = highlight(html.unescape(tweet["text"]), query_words)

                if query_words:
                    cur.execute(
                        "SELECT word FROM words WHERE word = ANY(%s)",
                        (query_words,),
                    )
                    found = {row["word"] for row in cur.fetchall()}
                    missing = [w for w in query_words if w not in found]

                    corrected = query_text
                    changed = False
                    for word in missing:
                        cur.execute(
                            """
                            SELECT word
                            FROM words
                            WHERE word %% %s
                            ORDER BY similarity(word, %s) DESC
                            LIMIT 1
                            """,
                            (word, word),
                        )
                        row = cur.fetchone()
                        if row is not None:
                            corrected = re.sub(
                                re.escape(word),
                                row["word"],
                                corrected,
                                count=1,
                                flags=re.IGNORECASE,
                            )
                            changed = True
                    if changed and corrected.lower() != query_text.lower():
                        suggestion = corrected

    return render_template(
        "search.html",
        query=query_text,
        tweets=tweets,
        page=page,
        has_more=has_more,
        suggestion=suggestion,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("id_users"):
        return redirect(url_for("home"))

    error = None
    if request.method == "POST":
        screen_name = clean_input(request.form.get("screen_name", "")).strip()
        password = clean_input(request.form.get("password", ""))

        if not screen_name or not password:
            error = "Please enter a username and password."
        elif (
            len(screen_name) > MAX_SCREEN_NAME_LENGTH
            or len(password) > MAX_PASSWORD_LENGTH
        ):
            error = "Username or password is too long."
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
        screen_name = clean_input(request.form.get("screen_name", "")).strip()
        password = clean_input(request.form.get("password", ""))
        confirm_password = clean_input(request.form.get("confirm_password", ""))

        if not screen_name or not password:
            error = "Please enter a username and password."
        elif (
            len(screen_name) > MAX_SCREEN_NAME_LENGTH
            or len(password) > MAX_PASSWORD_LENGTH
        ):
            error = "Username or password is too long."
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
        text = clean_input(request.form.get("text", "")).strip()
        if not text:
            error = "Message cannot be empty."
        elif len(text) > MAX_MESSAGE_LENGTH:
            error = f"Message must be {MAX_MESSAGE_LENGTH} characters or fewer."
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
