from flask import Flask, render_template, request, redirect, session
import sqlite3, pickle, os, re
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from difflib import get_close_matches

app = Flask(__name__)
app.secret_key = "supersecretkey123"

UPLOAD_FOLDER = "static/uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

# ---------------- LOAD ML MODEL ----------------
model = pickle.load(open("model.pkl", "rb"))
vectorizer = pickle.load(open("vectorizer.pkl", "rb"))

# ---------------- PROFANITY LIST ----------------
PROFANE_WORDS = [
    "fuck","bitch","shit","damn","asshole",
    "bastard","dick","pussy","slut",
    "idiot","stupid","moron","hate"
]

# ---------------- TEXT CLEANING ----------------
def remove_symbols(word):
    return re.sub(r'[^a-zA-Z]', '', word.lower())

def remove_repeated_chars(word):
    return re.sub(r'(.)\1+', r'\1', word)

def correct_profanity(word):
    match = get_close_matches(word, PROFANE_WORDS, cutoff=0.75)
    return match[0] if match else word

def clean_text(text):
    words = text.split()
    cleaned = []
    for w in words:
        w = remove_symbols(w)
        w = remove_repeated_chars(w)
        w = correct_profanity(w)
        cleaned.append(w)
    return " ".join(cleaned)

# ---------------- DATABASE ----------------
def get_db():
    conn = sqlite3.connect("database.db")
    conn.row_factory = sqlite3.Row
    return conn

# ---------------- CREATE TABLES ----------------
with get_db() as db:
    db.execute("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        password TEXT,
        role TEXT
    )
    """)
    db.execute("""
    CREATE TABLE IF NOT EXISTS posts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        caption TEXT,
        likes INTEGER DEFAULT 0,
        media TEXT
    )
    """)
    db.execute("""
    CREATE TABLE IF NOT EXISTS comments(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER,
        user_id INTEGER,
        text TEXT,
        is_toxic INTEGER DEFAULT 0
    )
    """)
    db.execute("""
    CREATE TABLE IF NOT EXISTS followers(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        follower_id INTEGER,
        following_id INTEGER,
        UNIQUE(follower_id, following_id)
    )
    """)

# ---------------- CREATE ADMIN ----------------
def create_admin():
    with get_db() as db:
        admin = db.execute("SELECT * FROM users WHERE role='admin'").fetchone()
        if not admin:
            db.execute(
                "INSERT INTO users (username,password,role) VALUES (?,?,?)",
                ("admin", generate_password_hash("admin123"), "admin")
            )
            db.commit()

# ---------------- LOGIN ----------------
@app.route("/", methods=["GET","POST"])
def login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        db = get_db()
        user = db.execute(
            "SELECT * FROM users WHERE username=?",
            (username,)
        ).fetchone()

        if user and check_password_hash(user["password"], password):
            session["user"] = dict(user)
            return redirect("/admin" if user["role"] == "admin" else "/feed")

    return render_template("login.html")

# ---------------- SIGNUP ----------------
@app.route("/signup", methods=["GET","POST"])
def signup():
    if request.method == "POST":
        try:
            with get_db() as db:
                db.execute(
                    "INSERT INTO users (username,password,role) VALUES (?,?,?)",
                    (request.form["username"],
                     generate_password_hash(request.form["password"]),
                     "user")
                )
                db.commit()
            return redirect("/")
        except:
            return "Username already exists"
    return render_template("signup.html")

# ---------------- LOGOUT ----------------
@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")

# ---------------- FEED ----------------
@app.route("/feed", methods=["GET","POST"])
def feed():
    if "user" not in session:
        return redirect("/")

    db = get_db()

    # Add comment
    if request.method == "POST":
        comment = request.form["comment"]
        post_id = request.form["post_id"]

        processed = clean_text(comment)
        vec = vectorizer.transform([processed])

        # SAFE TOXIC CHECK
        try:
            prob = model.predict_proba(vec)[0][1]   # probability of toxic
            toxic = 1 if prob >= 0.80 else 0       # strong threshold
        except:
            prediction = model.predict(vec)[0]
            toxic = int(prediction)

        db.execute(
            "INSERT INTO comments (post_id,user_id,text,is_toxic) VALUES (?,?,?,?)",
            (post_id, session["user"]["id"], comment, toxic)
        )
        db.commit()

    posts = db.execute("""
        SELECT posts.*, users.username
        FROM posts
        JOIN users ON posts.user_id = users.id
        ORDER BY posts.id DESC
    """).fetchall()

    # Admin sees all comments
    if session["user"]["role"] == "admin":
        comments = db.execute("""
            SELECT comments.*, users.username
            FROM comments
            JOIN users ON comments.user_id = users.id
            ORDER BY comments.id DESC
        """).fetchall()
    else:
        comments = db.execute("""
            SELECT comments.*, users.username
            FROM comments
            JOIN users ON comments.user_id = users.id
            WHERE comments.is_toxic = 0
            ORDER BY comments.id DESC
        """).fetchall()

    return render_template("feed.html", posts=posts, comments=comments)

# ---------------- CREATE POST ----------------
@app.route("/create", methods=["GET","POST"])
def create():
    if "user" not in session:
        return redirect("/")

    if request.method == "POST":
        file = request.files["media"]
        filename = None

        if file and file.filename != "":
            filename = secure_filename(file.filename)
            file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))

        with get_db() as db:
            db.execute("""
                INSERT INTO posts (user_id,caption,likes,media)
                VALUES (?,?,?,?)
            """, (session["user"]["id"],
                  request.form["caption"],
                  0,
                  filename))
            db.commit()

        return redirect("/feed")

    return render_template("create_post.html")

# ---------------- LIKE ----------------
@app.route("/like/<int:pid>")
def like(pid):
    if "user" not in session:
        return redirect("/")

    with get_db() as db:
        db.execute("UPDATE posts SET likes = likes + 1 WHERE id=?", (pid,))
        db.commit()
    return redirect("/feed")

# ---------------- FOLLOW ----------------
@app.route("/follow/<username>")
def follow(username):
    if "user" not in session:
        return redirect("/")

    db = get_db()
    target = db.execute(
        "SELECT * FROM users WHERE username=?",
        (username,)
    ).fetchone()

    if target and target["id"] != session["user"]["id"]:
        try:
            db.execute("""
                INSERT INTO followers (follower_id,following_id)
                VALUES (?,?)
            """, (session["user"]["id"], target["id"]))
            db.commit()
        except:
            pass

    return redirect(f"/profile/{username}")

# ---------------- PROFILE ----------------
@app.route("/profile/<username>")
def profile(username):
    if "user" not in session:
        return redirect("/")

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE username=?",
        (username,)
    ).fetchone()

    if not user:
        return "User not found"

    posts = db.execute("""
        SELECT * FROM posts
        WHERE user_id=?
        ORDER BY id DESC
    """, (user["id"],)).fetchall()

    followers = db.execute(
        "SELECT COUNT(*) FROM followers WHERE following_id=?",
        (user["id"],)
    ).fetchone()[0]

    following = db.execute(
        "SELECT COUNT(*) FROM followers WHERE follower_id=?",
        (user["id"],)
    ).fetchone()[0]

    return render_template("profile.html",
                           user=user,
                           posts=posts,
                           followers=followers,
                           following=following)

# ---------------- ADMIN DASHBOARD ----------------
@app.route("/admin")
def admin():
    if "user" not in session or session["user"]["role"] != "admin":
        return redirect("/")

    db = get_db()

    toxic_comments = db.execute("""
        SELECT comments.id, comments.text,
               posts.caption, users.username
        FROM comments
        JOIN posts ON comments.post_id = posts.id
        JOIN users ON comments.user_id = users.id
        WHERE comments.is_toxic = 1
        ORDER BY comments.id DESC
    """).fetchall()

    stats = db.execute("""
        SELECT posts.id, posts.caption, users.username,
        COALESCE(SUM(CASE WHEN comments.is_toxic=1 THEN 1 ELSE 0 END),0) as toxic_count,
        COALESCE(SUM(CASE WHEN comments.is_toxic=0 THEN 1 ELSE 0 END),0) as positive_count
        FROM posts
        LEFT JOIN comments ON posts.id = comments.post_id
        JOIN users ON posts.user_id = users.id
        GROUP BY posts.id
    """).fetchall()

    return render_template("admin.html",
                           toxic_comments=toxic_comments,
                           stats=stats)

# ---------------- DELETE COMMENT ----------------
@app.route("/delete/<int:cid>")
def delete_comment(cid):
    if "user" not in session or session["user"]["role"] != "admin":
        return redirect("/")

    with get_db() as db:
        db.execute("DELETE FROM comments WHERE id=?", (cid,))
        db.commit()

    return redirect("/admin")

# ---------------- RUN ----------------
if __name__ == "__main__":
    create_admin()
    app.run(debug=True)
