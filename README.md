# Maths Class — Private Chat + Photo Room

A private, two-person classroom room: live chat plus instant photo sharing,
running alongside your Google Meet class instead of juggling WhatsApp for
every photo.

## Security model

- **Exactly two accounts, ever.** There's no signup page and no code path
  that creates a third account. Roles are fixed: teacher and student.
- **Passwords are never stored in plain text.** Only salted hashes are
  kept, in the database.
- **Self-service password changes and resets.**
  - Logged-in users can change their password any time from the app
    (requires the current password).
  - "Forgot password" sends a one-time link to the account's registered
    email. The link expires in 15 minutes and stops working the instant
    it's used once — reusing an old link is rejected.
  - The app never reveals whether a username exists — "forgot password"
    always shows the same message either way, so an attacker can't use it
    to discover valid usernames.
- **Brute-force protection, two layers deep.**
  - Per-account lockout: 5 wrong passwords locks that account for 15
    minutes, regardless of which IP address is trying.
  - Per-IP rate limiting on login and password-reset requests, so even
    spreading guesses across many accounts is throttled.
- **Every page requires a valid session.** Chat, photo sending, and the
  Socket.IO connection itself are all rejected outright without a logged-in
  session — there's no "read-only" or anonymous path into the room.
- **Uploaded photos are sanitized**, not just stored. Every image is
  re-processed through Pillow before saving: this strips hidden metadata
  and rejects any file that isn't genuinely a valid image, closing a
  common upload-based attack path.
- **Browser-level hardening** via security headers (Content-Security-Policy,
  HSTS, no inline scripts allowed), CSRF protection on every form, and
  secure/HTTP-only session cookies.
- **HTTPS enforced** in production — Render provides this automatically,
  and the app additionally enforces it at the framework level.

No one gets in without both the private URL and one of the two account
passwords — and there is no path for a third person to ever get an account.

## 1. Set up the database (Neon)

1. Create a free project at neon.tech.
2. Copy the **pooled** connection string (Dashboard → your project →
   Connection Details). Keep the full string, including
   `?sslmode=require` and any `channel_binding` parameter Neon adds.

## 2. Set up email for password resets (Gmail, free)

1. On the Gmail account you'll send resets from, turn on **2-Step
   Verification** (Google Account → Security).
2. Create an **App Password**: myaccount.google.com/apppasswords → choose
   "Mail" → generate. You'll get a 16-character code.
3. Keep that code — it goes in `MAIL_PASSWORD`, never your real Gmail
   password.

## 3. Generate your secrets locally

```bash
pip install werkzeug
python make_password_hash.py     # run once for the teacher's password
python make_password_hash.py     # run again for the student's password
python -c "import secrets; print(secrets.token_hex(32))"   # SECRET_KEY
```

Keep all of these somewhere private — never in chat, tickets, or a public
repo.

## 4. Deploy to Render

1. Push this project to a **private** GitHub repo.
2. Render → New → Web Service → connect the repo.
3. Build command: `pip install -r requirements.txt` (the `Procfile`
   already sets the correct start command for real-time chat to work).
4. Add these environment variables in Render's dashboard:

   | Key | Value |
   |---|---|
   | `APP_NAME` | e.g. `Maths Class` |
   | `SECRET_KEY` | random key from step 3 |
   | `DATABASE_URL` | your Neon pooled connection string |
   | `TEACHER_USERNAME` | e.g. `teacher` |
   | `TEACHER_EMAIL` | teacher's real email (for password resets) |
   | `TEACHER_PASSWORD_HASH` | hash from step 3 |
   | `STUDENT_USERNAME` | e.g. `student` |
   | `STUDENT_EMAIL` | student's real email (for password resets) |
   | `STUDENT_PASSWORD_HASH` | hash from step 3 |
   | `MAIL_SERVER` | `smtp.gmail.com` |
   | `MAIL_PORT` | `587` |
   | `MAIL_USERNAME` | the Gmail address from step 2 |
   | `MAIL_PASSWORD` | the app password from step 2 |
   | `FLASK_ENV` | `production` |

5. Deploy. On first boot the app creates its database tables and seeds
   the two accounts automatically — no manual SQL needed.

## 5. Daily use

- Open the Render URL in a tab alongside Google Meet.
- Sign in. Change your password any time from the header link.
- Forgot it entirely? Use "Forgot password?" on the sign-in page — a
  reset link arrives by email within a minute or two.
- Teacher and student send text or photos; everything appears instantly
  for both and stays saved for later review.

## About Render's free tier

Free services sleep after inactivity and take 30–60 seconds to wake on
the first request. Open the link a minute or two before a 9 AM class, or
move to a paid instance if always-on matters.

## Handing this off to a client

Everything a client needs to run this independently is in this README.
The only things you'll need to give them separately (never in writing
over an insecure channel) are the initial account credentials you set up
in step 4 — after their first login, they can change those themselves.
