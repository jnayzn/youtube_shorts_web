import os
import subprocess
from datetime import date

from flask import Flask, render_template, request, redirect, url_for, send_from_directory
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    login_required,
    logout_user,
    current_user
)
from werkzeug.security import generate_password_hash, check_password_hash
from yt_dlp import YoutubeDL
import stripe

# ======================================================
# PATHS
# ======================================================

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
VIDEO_DIR = os.path.join(BASE_DIR, "videos")
CLIP_DIR = os.path.join(BASE_DIR, "clips")

os.makedirs(INSTANCE_DIR, exist_ok=True)
os.makedirs(VIDEO_DIR, exist_ok=True)
os.makedirs(CLIP_DIR, exist_ok=True)

DB_PATH = os.path.join(INSTANCE_DIR, "app.db")

# ======================================================
# APP INIT
# ======================================================

app = Flask(__name__)
app.secret_key = "CHANGE_THIS_SECRET_KEY"

app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{DB_PATH}"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"

# ======================================================
# STRIPE (MODE TEST)
# ======================================================

import os
import stripe

stripe.api_key = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_PRICE_ID = os.environ.get("STRIPE_PRICE_ID")

if not stripe.api_key or not STRIPE_PRICE_ID:
    raise RuntimeError("Stripe keys missing. Set STRIPE_SECRET_KEY and STRIPE_PRICE_ID.")


# ======================================================
# MODELS
# ======================================================
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)

    subscription = db.Column(db.String(20), default="free")
    daily_count = db.Column(db.Integer, default=0)
    last_used = db.Column(db.Date, default=date.today)

    is_admin = db.Column(db.Boolean, default=False)

# ======================================================
# LOGIN MANAGER
# ======================================================

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ======================================================
# BUSINESS LOGIC
# ======================================================

def can_generate(user):
    today = date.today()

    if user.last_used != today:
        user.daily_count = 0
        user.last_used = today
        db.session.commit()

    if user.subscription == "free" and user.daily_count >= 3:
        return False

    return True

def clean_folders():
    for folder in [VIDEO_DIR, CLIP_DIR]:
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            if os.path.isfile(p):
                os.remove(p)

def download_video(url):
    ydl_opts = {
        "format": "best[ext=mp4]/best",
        "outtmpl": os.path.join(VIDEO_DIR, "video.%(ext)s"),
        "quiet": True,
        "noplaylist": True,
    }

    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return info["duration"]

def split_vertical_video(duration):
    clips = []
    start = 0
    index = 1

    while start < duration:
        filename = f"short_{index:02d}.mp4"
        output = os.path.join(CLIP_DIR, filename)

        cmd = [
            "ffmpeg", "-y",
            "-i", os.path.join(VIDEO_DIR, "video.mp4"),
            "-ss", str(start),
            "-t", "30",
            "-vf",
            "scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "fast",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            output
        ]

        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        if os.path.exists(output):
            clips.append(filename)

        start += 30
        index += 1

    return clips

# ======================================================
# AUTH ROUTES
# ======================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]

        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password, password):
            login_user(user)
            return redirect(url_for("dashboard"))

        return render_template("login.html", error="Identifiants invalides")

    return render_template("login.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form["email"]
        password = generate_password_hash(request.form["password"])

        if User.query.filter_by(email=email).first():
            return render_template("register.html", error="Email déjà utilisé")

        user = User(email=email, password=password)
        db.session.add(user)
        db.session.commit()

        return redirect(url_for("login"))

    return render_template("register.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))

# ======================================================
# PAGES
# ======================================================

@app.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", user=current_user)
@app.route("/pricing")
@login_required
def pricing():
    return render_template("pricing.html", user=current_user)


@app.route("/admin")
@login_required
def admin_panel():
    if not current_user.is_admin:
        return redirect(url_for("dashboard"))

    users = User.query.all()
    return render_template("admin.html", users=users, user=current_user)

# ======================================================
# STRIPE
# ======================================================

@app.route("/create-checkout-session", methods=["POST"])
@login_required
def create_checkout_session():
    session = stripe.checkout.Session.create(
        payment_method_types=["card"],
        mode="subscription",
        line_items=[{
            "price": STRIPE_PRICE_ID,
            "quantity": 1,
        }],
        success_url=url_for("upgrade_success", _external=True),
        cancel_url=url_for("pricing", _external=True),
        customer_email=current_user.email,
    )
    return redirect(session.url)

@app.route("/upgrade-success")
@login_required
def upgrade_success():
    current_user.subscription = "pro"
    db.session.commit()
    return redirect(url_for("dashboard"))

# ======================================================
# APP (GENERATOR)
# ======================================================

@app.route("/app", methods=["GET", "POST"])
@login_required
def app_page():
    clips = []
    error = None

    if request.method == "POST":
        if not can_generate(current_user):
            error = "Limite journalière atteinte (3 vidéos / jour). Passez Pro."
        else:
            try:
                clean_folders()
                duration = download_video(request.form["url"])
                clips = split_vertical_video(duration)

                current_user.daily_count += 1
                db.session.commit()
            except Exception as e:
                error = str(e)

    return render_template("index.html", clips=clips, error=error, user=current_user)

@app.route("/clips/<filename>")
@login_required
def download_clip(filename):
    return send_from_directory(CLIP_DIR, filename, as_attachment=True)

# ======================================================
# DB INIT
# ======================================================

with app.app_context():
    db.create_all()

with app.app_context():
    admin = User.query.filter_by(email="azizbjn1919@gmail.com").first()
    if admin:
        admin.is_admin = True
        db.session.commit()
with app.app_context():
    user = User.query.filter_by(email="azizbjn1919@gmail.com").first()
    if user:
        user.is_admin = True
        db.session.commit()
        print("ADMIN ACTIVÉ POUR azizbjn1919@gmail.com")


# ======================================================
# RUN
# ======================================================

if __name__ == "__main__":
    app.run(debug=True)
