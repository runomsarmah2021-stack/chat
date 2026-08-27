"""
Run this locally to generate a password hash to paste into Render's
environment variables. Never store the plain password anywhere.

Usage:
    python make_password_hash.py
"""
from getpass import getpass
from werkzeug.security import generate_password_hash

pw = getpass("Enter the password to hash: ")
print("\nPut this in your Render env var:\n")
print(generate_password_hash(pw))
