import eventlet
eventlet.monkey_patch()

import os
import io
import base64
import secrets
from datetime import datetime, timedelta

from flask import Flask, render_template, redirect, url_for, request, session, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user, logout_user,
    login_required, current_user
)
from flask_socketio import SocketIO, emit, disconnect, join_room, leave_room
from flask_wtf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman
from flask_mail import Mail, Message as MailMessage
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import text
from PIL import Image

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ["DATABASE_URL"].replace(
    "postgres://", "postgresql://", 1
)
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}

IS_PROD = os.environ.get("FLASK_ENV") != "development"

app.config["SESSION_COOKIE_SECURE"] = IS_PROD
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_VOICE_BYTES = 6 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

ALLOWED_FILE_EXTENSIONS = {
    "pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx",
    "txt", "csv", "zip", "rtf",
}

# Mail (Gmail SMTP)
app.config["MAIL_SERVER"] = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
app.config["MAIL_PORT"] = int(os.environ.get("MAIL_PORT", 587))
app.config["MAIL_USE_TLS"] = True
app.config["MAIL_USERNAME"] = os.environ.get("MAIL_USERNAME")
app.config["MAIL_PASSWORD"] = os.environ.get("MAIL_PASSWORD")
app.config["MAIL_DEFAULT_SENDER"] = os.environ.get("MAIL_USERNAME")

APP_NAME = os.environ.get("APP_NAME", "Maths Class")

db = SQLAlchemy(app)
csrf = CSRFProtect(app)
mail = Mail(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"

limiter = Limiter(get_remote_address, app=app, storage_uri="memory://")

Talisman(
    app,
    force_https=IS_PROD,
    strict_transport_security=IS_PROD,
    session_cookie_secure=IS_PROD,
    content_security_policy={
        "default-src": "'self'",
        "img-src": ["'self'", "data:"],
        "media-src": ["'self'", "data:"],
        "script-src": ["'self'", "https://cdnjs.cloudflare.com"],
        "style-src": ["'self'"],
        "connect-src": ["'self'", "wss:", "https:"],
    },
)

socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet", manage_session=True)

reset_serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])
RESET_TOKEN_MAX_AGE = 15 * 60  # 15 minutes

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class User(db.Model, UserMixin):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    role = db.Column(db.String(16), nullable=False)  # 'teacher' / 'student'
    username = db.Column(db.String(64), unique=True, nullable=False)
    email = db.Column(db.String(255), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    failed_attempts = db.Column(db.Integer, default=0, nullable=False)
    locked_until = db.Column(db.DateTime, nullable=True)
    last_seen = db.Column(db.DateTime, nullable=True)

    @property
    def display_name(self):
        return "Teacher" if self.role == "teacher" else self.username

    def is_locked(self):
        return bool(self.locked_until and self.locked_until > datetime.utcnow())


class Conversation(db.Model):
    __tablename__ = "conversations"
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.utcnow())

    student = db.relationship("User", foreign_keys=[student_id])


class Message(db.Model):
    __tablename__ = "messages"
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("conversations.id"), nullable=True)
    sender = db.Column(db.String(16), nullable=False)  # 'teacher' / 'student'
    msg_type = db.Column(db.String(8), nullable=False)  # text / image / file / voice
    content = db.Column(db.Text, nullable=False)
    file_name = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(10), default="sent", nullable=False)  # sent/delivered/read
    created_at = db.Column(db.DateTime, default=lambda: datetime.utcnow())

    def to_dict(self):
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "sender": self.sender,
            "type": self.msg_type,
            "content": self.content,
            "file_name": self.file_name,
            "status": self.status,
            "time": self.created_at.isoformat(),
        }


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def get_teacher():
    return User.query.filter_by(role="teacher").first()


def get_or_create_conversation(student):
    convo = Conversation.query.filter_by(student_id=student.id).first()
    if not convo:
        convo = Conversation(student_id=student.id)
        db.session.add(convo)
        db.session.commit()
    return convo


def conversation_for(user, conversation_id):
    """Return the conversation only if `user` is allowed to view it."""
    convo = db.session.get(Conversation, conversation_id)
    if not convo:
        return None
    if user.role == "teacher":
        return convo
    if user.role == "student" and convo.student_id == user.id:
        return convo
    return None


def run_migrations():
    """Idempotent, safe-to-run-every-boot schema upgrade for existing
    Postgres databases created by the earlier single-room version."""
    statements = [
        "ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_key",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen TIMESTAMP",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS conversation_id INTEGER",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_name VARCHAR(255)",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS status VARCHAR(10) DEFAULT 'sent'",
    ]
    for stmt in statements:
        try:
            db.session.execute(text(stmt))
            db.session.commit()
        except Exception:
            db.session.rollback()

    # Backfill: give every existing student a conversation, and attach any
    # orphaned messages (from the old single shared room) to it.
    try:
        students = User.query.filter_by(role="student").all()
        for student in students:
            convo = get_or_create_conversation(student)
            db.session.execute(
                text("UPDATE messages SET conversation_id = :cid WHERE conversation_id IS NULL"),
                {"cid": convo.id},
            )
            db.session.commit()
    except Exception:
        db.session.rollback()


def seed_accounts():
    seeds = [
        ("teacher", os.environ.get("TEACHER_USERNAME"), os.environ.get("TEACHER_EMAIL"),
         os.environ.get("TEACHER_PASSWORD_HASH")),
        ("student", os.environ.get("STUDENT_USERNAME"), os.environ.get("STUDENT_EMAIL"),
         os.environ.get("STUDENT_PASSWORD_HASH")),
    ]
    for role, username, email, pw_hash in seeds:
        if not username or not pw_hash:
            continue
        existing = User.query.filter_by(username=username).first()
        if existing:
            continue
        db.session.add(User(role=role, username=username, email=email, password_hash=pw_hash))
    db.session.commit()


with app.app_context():
    db.create_all()
    run_migrations()
    seed_accounts()


def send_reset_email(user):
    token = reset_serializer.dumps({"uid": user.id, "pw": user.password_hash[-16:]})
    link = url_for("reset_password", token=token, _external=True)
    msg = MailMessage(
        subject=f"{APP_NAME} — password reset",
        recipients=[user.email],
        body=(
            f"A password reset was requested for your {APP_NAME} account.\n\n"
            f"Reset your password here (expires in 15 minutes):\n{link}\n\n"
            "If you didn't request this, you can ignore this email — "
            "your password will not change."
        ),
    )
    mail.send(msg)


# ---------------------------------------------------------------------------
# Active-conversation tracking (in-memory; requires a single gunicorn worker)
# ---------------------------------------------------------------------------
active_conv = {}                   # user_id -> conversation_id currently open


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per 15 minutes")
def login():
    if current_user.is_authenticated:
        return redirect(url_for("chat"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter_by(username=username).first()

        if user and user.is_locked():
            flash("This account is temporarily locked due to repeated failed sign-ins. Try again later.")
            return redirect(url_for("login"))

        if user and check_password_hash(user.password_hash, password):
            user.failed_attempts = 0
            user.locked_until = None
            db.session.commit()
            login_user(user)
            session.permanent = True
            return redirect(url_for("chat"))

        if user:
            user.failed_attempts += 1
            if user.failed_attempts >= MAX_FAILED_ATTEMPTS:
                user.locked_until = datetime.utcnow() + timedelta(minutes=LOCKOUT_MINUTES)
            db.session.commit()

        flash("Incorrect username or password.")
        return redirect(url_for("login"))

    return render_template("login.html", app_name=APP_NAME)


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


@app.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour")
def forgot_password():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = User.query.filter_by(username=username).first()
        if user and user.email:
            try:
                send_reset_email(user)
            except Exception:
                pass
        flash("If that account exists, a reset link has been sent to its email address.")
        return redirect(url_for("login"))
    return render_template("forgot_password.html", app_name=APP_NAME)


@app.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def reset_password(token):
    try:
        data = reset_serializer.loads(token, max_age=RESET_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        flash("That reset link is invalid or has expired. Request a new one.")
        return redirect(url_for("forgot_password"))

    user = db.session.get(User, data.get("uid"))
    if not user or user.password_hash[-16:] != data.get("pw"):
        flash("That reset link is invalid or has expired. Request a new one.")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        new_password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if len(new_password) < 8:
            flash("Password must be at least 8 characters.")
            return render_template("reset_password.html", app_name=APP_NAME, token=token)
        if new_password != confirm:
            flash("Passwords don't match.")
            return render_template("reset_password.html", app_name=APP_NAME, token=token)

        user.password_hash = generate_password_hash(new_password)
        user.failed_attempts = 0
        user.locked_until = None
        db.session.commit()
        flash("Password updated. You can sign in now.")
        return redirect(url_for("login"))

    return render_template("reset_password.html", app_name=APP_NAME, token=token)


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new_password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        if not check_password_hash(current_user.password_hash, current):
            flash("Current password is incorrect.")
            return render_template("change_password.html", app_name=APP_NAME)
        if len(new_password) < 8:
            flash("New password must be at least 8 characters.")
            return render_template("change_password.html", app_name=APP_NAME)
        if new_password != confirm:
            flash("New passwords don't match.")
            return render_template("change_password.html", app_name=APP_NAME)

        current_user.password_hash = generate_password_hash(new_password)
        db.session.commit()
        flash("Password updated.")
        return redirect(url_for("chat"))

    return render_template("change_password.html", app_name=APP_NAME)


# ---------------------------------------------------------------------------
# Teacher: add a student
# ---------------------------------------------------------------------------
@app.route("/add-student", methods=["GET", "POST"])
@login_required
def add_student():
    if current_user.role != "teacher":
        return redirect(url_for("chat"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        if not username or not password:
            flash("Username and password are required.")
            return render_template("add_student.html", app_name=APP_NAME)
        if len(password) < 8:
            flash("Password must be at least 8 characters.")
            return render_template("add_student.html", app_name=APP_NAME)
        if User.query.filter_by(username=username).first():
            flash("That username is already taken.")
            return render_template("add_student.html", app_name=APP_NAME)

        student = User(
            role="student",
            username=username,
            email=email or f"{username}@example.com",
            password_hash=generate_password_hash(password),
        )
        db.session.add(student)
        db.session.commit()
        convo = get_or_create_conversation(student)

        flash(f"Student '{username}' added. Share their username and password with them.")
        return redirect(url_for("chat", conv=convo.id))

    return render_template("add_student.html", app_name=APP_NAME)


# ---------------------------------------------------------------------------
# Chat page
# ---------------------------------------------------------------------------
@app.route("/")
@login_required
def chat():
    if current_user.role == "teacher":
        conversations = Conversation.query.join(User, Conversation.student_id == User.id).all()

        contacts = []
        for convo in conversations:
            last_msg = (
                Message.query.filter_by(conversation_id=convo.id)
                .order_by(Message.created_at.desc())
                .first()
            )
            unread_count = Message.query.filter(
                Message.conversation_id == convo.id,
                Message.sender == "student",
                Message.status != "read",
            ).count()
            if last_msg is None:
                preview = ""
            elif last_msg.msg_type == "text":
                preview = last_msg.content[:40]
            elif last_msg.msg_type == "image":
                preview = "📷 Photo"
            elif last_msg.msg_type == "file":
                preview = "📄 File"
            else:
                preview = "🎤 Voice note"

            contacts.append({
                "conversation_id": convo.id,
                "student_id": convo.student_id,
                "name": convo.student.username,
                "last_message": preview,
                "last_time": last_msg.created_at.isoformat() if last_msg else "",
                "unread_count": unread_count,
            })
        contacts.sort(key=lambda c: c["last_time"], reverse=True)

        requested_conv = request.args.get("conv", type=int)
        active_conversation_id = requested_conv or (contacts[0]["conversation_id"] if contacts else None)

        messages = []
        if active_conversation_id:
            history = (
                Message.query.filter_by(conversation_id=active_conversation_id)
                .order_by(Message.created_at.asc())
                .limit(300)
                .all()
            )
            messages = [m.to_dict() for m in history]

        return render_template(
            "chat.html",
            app_name=APP_NAME,
            role="teacher",
            display_name=current_user.display_name,
            contacts=contacts,
            active_conversation_id=active_conversation_id,
            history=messages,
        )

    # student
    convo = get_or_create_conversation(current_user)
    history = (
        Message.query.filter_by(conversation_id=convo.id)
        .order_by(Message.created_at.asc())
        .limit(300)
        .all()
    )
    return render_template(
        "chat.html",
        app_name=APP_NAME,
        role="student",
        display_name=current_user.display_name,
        contacts=[],
        active_conversation_id=convo.id,
        history=[m.to_dict() for m in history],
    )


@app.route("/api/conversation/<int:conversation_id>/messages")
@login_required
def api_messages(conversation_id):
    convo = conversation_for(current_user, conversation_id)
    if not convo:
        return jsonify({"error": "not found"}), 404

    history = (
        Message.query.filter_by(conversation_id=convo.id)
        .order_by(Message.created_at.asc())
        .limit(300)
        .all()
    )
    other_role = "student" if current_user.role == "teacher" else "teacher"
    unread = Message.query.filter(
        Message.conversation_id == convo.id,
        Message.sender == other_role,
        Message.status != "read",
    ).all()
    for m in unread:
        m.status = "read"
    if unread:
        db.session.commit()
        socketio.emit(
            "read_receipt",
            {"conversation_id": convo.id},
            room=f"conv_{convo.id}",
        )

    return jsonify({
        "conversation_id": convo.id,
        "name": convo.student.username,
        "messages": [m.to_dict() for m in history],
    })


# ---------------------------------------------------------------------------
# Socket.IO
# ---------------------------------------------------------------------------
@socketio.on("connect")
def on_connect():
    if not current_user.is_authenticated:
        disconnect()
        return False
    current_user.last_seen = datetime.utcnow()
    db.session.commit()


@socketio.on("disconnect")
def on_disconnect():
    if not current_user.is_authenticated:
        return
    active_conv.pop(current_user.id, None)
    current_user.last_seen = datetime.utcnow()
    db.session.commit()


@socketio.on("join_conversation")
def on_join_conversation(data):
    if not current_user.is_authenticated:
        return
    conversation_id = (data or {}).get("conversation_id")
    convo = conversation_for(current_user, conversation_id)
    if not convo:
        return

    join_room(f"conv_{convo.id}")
    active_conv[current_user.id] = convo.id

    other_role = "student" if current_user.role == "teacher" else "teacher"
    unread = Message.query.filter(
        Message.conversation_id == convo.id,
        Message.sender == other_role,
        Message.status != "read",
    ).all()
    for m in unread:
        m.status = "read"
    if unread:
        db.session.commit()
        emit("read_receipt", {"conversation_id": convo.id}, room=f"conv_{convo.id}")


@socketio.on("leave_conversation")
def on_leave_conversation(data):
    if not current_user.is_authenticated:
        return
    conversation_id = (data or {}).get("conversation_id")
    if conversation_id:
        leave_room(f"conv_{conversation_id}")
    if active_conv.get(current_user.id) == conversation_id:
        active_conv.pop(current_user.id, None)


@socketio.on("typing")
def on_typing(data):
    if not current_user.is_authenticated:
        return
    conversation_id = (data or {}).get("conversation_id")
    convo = conversation_for(current_user, conversation_id)
    if not convo:
        return
    emit(
        "typing",
        {"conversation_id": convo.id, "sender": current_user.role},
        room=f"conv_{convo.id}",
        include_self=False,
    )


def _recipient_id(convo, sender_role):
    if sender_role == "teacher":
        return convo.student_id
    teacher = get_teacher()
    return teacher.id if teacher else None


def _status_for_new_message(convo, sender_role):
    recipient_id = _recipient_id(convo, sender_role)
    if recipient_id is not None and active_conv.get(recipient_id) == convo.id:
        return "read"
    return "sent"


@socketio.on("send_message")
def on_send_message(data):
    if not current_user.is_authenticated:
        disconnect()
        return
    data = data or {}
    conversation_id = data.get("conversation_id")
    convo = conversation_for(current_user, conversation_id)
    if not convo:
        return

    msg_type = data.get("type", "text")
    status = _status_for_new_message(convo, current_user.role)

    if msg_type == "text":
        text_content = (data.get("text") or "").strip()
        if not text_content or len(text_content) > 4000:
            return
        msg = Message(conversation_id=convo.id, sender=current_user.role,
                      msg_type="text", content=text_content, status=status)

    elif msg_type == "image":
        raw_b64 = data.get("image", "")
        if not raw_b64 or "," not in raw_b64:
            return
        _, b64data = raw_b64.split(",", 1)
        try:
            raw_bytes = base64.b64decode(b64data)
        except Exception:
            return
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            return
        try:
            img = Image.open(io.BytesIO(raw_bytes))
            img.verify()
            img = Image.open(io.BytesIO(raw_bytes))
            img = img.convert("RGB")
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=72, optimize=True)
            clean_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            content = f"data:image/jpeg;base64,{clean_b64}"
        except Exception:
            return
        msg = Message(conversation_id=convo.id, sender=current_user.role,
                      msg_type="image", content=content, status=status)

    elif msg_type == "file":
        raw_b64 = data.get("file", "")
        file_name = (data.get("file_name") or "file").strip()[:200]
        ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        if ext not in ALLOWED_FILE_EXTENSIONS:
            return
        if not raw_b64 or "," not in raw_b64:
            return
        _, b64data = raw_b64.split(",", 1)
        try:
            raw_bytes = base64.b64decode(b64data)
        except Exception:
            return
        if len(raw_bytes) > MAX_FILE_BYTES:
            return
        msg = Message(conversation_id=convo.id, sender=current_user.role,
                      msg_type="file", content=raw_b64, file_name=file_name, status=status)

    elif msg_type == "voice":
        raw_b64 = data.get("audio", "")
        if not raw_b64 or "," not in raw_b64:
            return
        _, b64data = raw_b64.split(",", 1)
        try:
            raw_bytes = base64.b64decode(b64data)
        except Exception:
            return
        if len(raw_bytes) > MAX_VOICE_BYTES:
            return
        msg = Message(conversation_id=convo.id, sender=current_user.role,
                      msg_type="voice", content=raw_b64, status=status)

    else:
        return

    db.session.add(msg)
    db.session.commit()
    msg_dict = msg.to_dict()
    if data.get("temp_id"):
        msg_dict["temp_id"] = data.get("temp_id")
    emit("new_message", msg_dict, room=f"conv_{convo.id}")


if __name__ == "__main__":
    socketio.run(app, debug=False)
