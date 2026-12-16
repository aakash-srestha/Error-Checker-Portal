"""
app/admin/__init__.py
=====================

Separate Admin Panel blueprint package.

Access to every route in this package is restricted exclusively to authenticated
users with `User.is_admin == True`.
"""
